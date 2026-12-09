from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple

from civicpulse.agents.scout import onboard_jurisdiction
from civicpulse.pipeline.dual_checklist import build_dual_layer_report


def build_ocd_division_id(name: str, state: str = "CO", level: str = "city") -> str:
    """Builds a canonical CivicPulse OCD division ID from a jurisdiction name."""
    cleaned = re.sub(
        r"\b(city|town|village|county|board|council|of|education|commissioners|trustees|school|district)\b",
        "",
        name,
        flags=re.I,
    )
    slug = re.sub(r"[^a-z0-9]+", "_", cleaned.strip().lower()).strip("_") or "unknown"
    st = (state or "CO").strip().lower()
    seg = {"city": "place", "county": "county", "school_district": "school_district"}.get(level, "place")
    return f"ocd-division/country:us/state:{st}/{seg}:{slug}"


def make_scout_job_handler(
    *,
    db_path: Path | str,
    dry_run: bool = False,
    onboard_fn: Callable[..., Dict[str, Any]] = onboard_jurisdiction,
):
    """Wraps scout.onboard_jurisdiction as a swarm DAG stage (leaves status unclaimed until parity gate)."""
    def _handler(job: Dict[str, Any]) -> Tuple[bool, Dict[str, Any], str]:
        payload = json.loads(job.get("payload_json") or "{}")
        name = payload.get("jurisdiction_name") or job["jurisdiction_id"]
        state = payload.get("state") or "CO"
        level = payload.get("level") or "city"
        portal_url = payload.get("portal_url") or payload.get("landing_url") or None
        roster_url = payload.get("roster_url") or None

        if dry_run:
            return True, {
                "status": "dry_run",
                "jurisdiction_id": job["jurisdiction_id"],
                "landing_url": portal_url or "",
                "roster_url": roster_url or "",
            }, "deterministic"

        res = onboard_fn(
            name=name,
            state=state,
            level=level,
            portal_url=portal_url,
            roster_url=roster_url,
            activate=False,
            db_path=str(db_path),
        )
        found_url = res.get("portal_url") or portal_url or ""
        adapter = res.get("adapter_type") or "unclaimed"
        ok = bool(found_url) or adapter not in ("", "unclaimed")
        out = {
            "status": "ok" if ok else "needs_review",
            "jurisdiction_id": res.get("ocd_division_id") or job["jurisdiction_id"],
            "landing_url": found_url,
            "portal_url": found_url,
            "roster_url": res.get("roster_url") or roster_url or "",
            "detected_adapter": adapter,
            "error": "" if ok else f"Scout could not locate a reachable portal for {name}",
        }
        return ok, out, "deterministic"

    return _handler


def make_parity_gate_handler(
    *,
    db_path: Path | str,
    public_dir: Path = Path("public"),
    activate_on_pass: bool = True,
    dry_run: bool = False,
    checklist_fn: Callable[..., Dict[str, Any]] = build_dual_layer_report,
):
    """Runs the dual-layer internal gate for a jurisdiction and promotes it to active only on pass."""
    def _handler(job: Dict[str, Any]) -> Tuple[bool, Dict[str, Any], str]:
        jid = job["jurisdiction_id"]
        if dry_run:
            return True, {"status": "dry_run", "jurisdiction_id": jid, "activated": False}, "deterministic"

        report = checklist_fn(db_path=Path(db_path), public_dir=Path(public_dir))
        entry = (report.get("dual_layer") or {}).get(jid) or {}
        gate = entry.get("internal_gate") or {}
        comps = gate.get("components") or {}

        crit_fails = {
            k: v.get("detail") or "critical failure"
            for k, v in comps.items()
            if isinstance(v, dict) and v.get("status") == "fail" and v.get("severity") == "critical"
        }
        passed = bool(entry) and not crit_fails

        activated = False
        if passed and activate_on_pass:
            conn = sqlite3.connect(str(db_path))
            try:
                conn.execute(
                    "UPDATE jurisdictions SET status = 'active' WHERE ocd_division_id = ?",
                    (jid,),
                )
                conn.commit()
                activated = True
            finally:
                conn.close()

        return passed, {
            "status": "ok" if passed else "quarantined",
            "jurisdiction_id": jid,
            "activated": activated,
            "critical_failures": crit_fails,
            "error": "" if passed else f"Critical gate failures: {crit_fails}",
        }, "deterministic"

    return _handler
