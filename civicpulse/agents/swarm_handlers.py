from __future__ import annotations

import json
import re
import sqlite3
import tempfile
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

        report = checklist_fn(db_path=Path(db_path), public_dir=Path(public_dir), enqueue_agent_jobs=False)
        entry = (report.get("dual_layer") or {}).get(jid) or {}

        # Onboarding candidates start as 'unclaimed', which dual_checklist skips.
        # Temporarily activate to run the real gate, then roll back on failure.
        orig_status = None
        temp_activated = False
        if not entry:
            conn = sqlite3.connect(str(db_path))
            try:
                row = conn.execute(
                    "SELECT status FROM jurisdictions WHERE ocd_division_id = ?",
                    (jid,),
                ).fetchone()
                if row and row[0] != "active":
                    orig_status = row[0]
                    conn.execute(
                        "UPDATE jurisdictions SET status = 'active' WHERE ocd_division_id = ?",
                        (jid,),
                    )
                    conn.commit()
                    temp_activated = True
            finally:
                conn.close()

            if temp_activated:
                if checklist_fn is build_dual_layer_report:
                    from civicpulse.pipeline.exporter import export_all

                    with tempfile.TemporaryDirectory(prefix="cp_gate_") as tmp_dir:
                        staging_dir = Path(tmp_dir)
                        export_all(db_path=str(db_path), out_dir=staging_dir, run_backup=False)
                        report = checklist_fn(
                            db_path=Path(db_path),
                            public_dir=Path(public_dir),
                            enqueue_agent_jobs=False,
                            staging_data_dir=staging_dir,
                        )
                else:
                    report = checklist_fn(db_path=Path(db_path), public_dir=Path(public_dir), enqueue_agent_jobs=False)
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
        conn = sqlite3.connect(str(db_path))
        try:
            if passed and activate_on_pass:
                if not temp_activated:
                    conn.execute(
                        "UPDATE jurisdictions SET status = 'active' WHERE ocd_division_id = ?",
                        (jid,),
                    )
                    conn.commit()
                activated = True
            elif temp_activated and orig_status is not None:
                conn.execute(
                    "UPDATE jurisdictions SET status = ? WHERE ocd_division_id = ?",
                    (orig_status, jid),
                )
                conn.commit()
        finally:
            conn.close()

        err = ""
        if not passed:
            err = f"Critical gate failures: {crit_fails}" if crit_fails else f"Jurisdiction {jid} not found in dual_layer report"

        return passed, {
            "status": "ok" if passed else "quarantined",
            "jurisdiction_id": jid,
            "activated": activated,
            "critical_failures": crit_fails,
            "error": err,
        }, "deterministic"

    return _handler
