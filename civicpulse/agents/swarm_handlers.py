from __future__ import annotations

import json
import re
import sqlite3
import tempfile
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple

from civicpulse.agents.scout import build_onboarding_first_look, onboard_jurisdiction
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
    proposals_dir: Optional[Path] = None,
    probe_documents: bool = True,
):
    """Wraps scout.onboard_jurisdiction as a swarm DAG stage with a first-look operator handoff brief."""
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
        brief = build_onboarding_first_look(
            res,
            state=state,
            level=level,
            db_path=str(db_path),
            proposals_dir=proposals_dir,
            probe_documents=probe_documents,
        )
        found_url = res.get("portal_url") or portal_url or ""
        adapter = res.get("adapter_type") or "unclaimed"
        ok = bool(found_url) or adapter not in ("", "unclaimed")
        err = ""
        if not ok:
            err = brief["operator_actions"][0] if brief.get("operator_actions") else f"Scout could not locate a reachable portal for {name}"
        out = {
            "status": "ok" if ok else "needs_review",
            "jurisdiction_id": res.get("ocd_division_id") or job["jurisdiction_id"],
            "landing_url": found_url,
            "portal_url": found_url,
            "roster_url": res.get("roster_url") or roster_url or "",
            "detected_adapter": adapter,
            "readiness": brief.get("readiness", "needs_operator_action"),
            "blockers": brief.get("blockers") or [],
            "findings": brief.get("findings") or {},
            "operator_actions": brief.get("operator_actions") or [],
            "suggested_commands": brief.get("suggested_commands") or [],
            "brief_path": brief.get("brief_path") or "",
            "error": err,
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


INTAKE_COMPONENT_TO_JOB = {
    "roster": "agent_roster",
    "elected_roster": "agent_roster",
    "spatial": "agent_spatial",
    "spatial_boundaries": "agent_spatial",
    "adapter": "agent_adapter",
    "meeting_feed": "agent_adapter",
    "votes": "agent_votes",
    "votes_and_impact": "agent_votes",
    "briefing": "agent_briefing",
    "before_the_vote": "agent_briefing",
}


def sync_intake_to_swarm(
    db_path: Path | str,
    *,
    intake_url: Optional[str] = None,
    admin_token: Optional[str] = None,
    requests_override: Optional[list[Dict[str, Any]]] = None,
    dry_run: bool = False,
    ack_fn: Optional[Callable[[list[int]], None]] = None,
) -> Dict[str, Any]:
    """
    Pulls open resident requests from Cloudflare D1 `/api/intake` (or `requests_override`)
    and spawns onboarding DAGs (`jurisdiction_request`) or repair jobs (`data_fix`)
    with demand-weighted priority scoring.
    """
    import requests as _requests
    from civicpulse.agents.swarm import (
        enqueue_onboarding_workflow,
        enqueue_swarm_job,
        ensure_swarm_schema,
    )

    ensure_swarm_schema(db_path)

    if requests_override is not None:
        items = list(requests_override)
    else:
        if not intake_url or not admin_token:
            return {"fetched": 0, "workflows_enqueued": 0, "repair_jobs_enqueued": 0, "skipped": 0, "error": "Missing intake_url or admin_token"}
        resp = _requests.get(
            intake_url,
            params={"status": "open"},
            headers={"Authorization": f"Bearer {admin_token}"},
            timeout=20,
        )
        resp.raise_for_status()
        body = resp.json() or {}
        items = body.get("requests") if isinstance(body, dict) else body
        if not isinstance(items, list):
            items = []

    summary: Dict[str, Any] = {
        "fetched": len(items),
        "workflows_enqueued": 0,
        "repair_jobs_enqueued": 0,
        "skipped": 0,
        "workflow_ids": [],
        "acked_ids": [],
    }
    if not items:
        return summary

    # Group jurisdiction_requests by normalized jurisdiction_id for demand-weighted priority
    grouped_onboard: Dict[str, list[Dict[str, Any]]] = {}
    data_fixes: list[Dict[str, Any]] = []
    for req in items:
        rtype = (req.get("request_type") or "jurisdiction_request").strip().lower()
        if rtype == "data_fix":
            data_fixes.append(req)
        else:
            raw_jid = (req.get("jurisdiction_id") or "").strip()
            name = (req.get("jurisdiction_name") or raw_jid or "Unknown").strip()
            jid = raw_jid if raw_jid.startswith("ocd-division/") else build_ocd_division_id(name)
            grouped_onboard.setdefault(jid, []).append({**req, "_norm_jid": jid, "_norm_name": name})

    conn = sqlite3.connect(str(db_path))
    try:
        # Check which jurisdictions already have an active/queued onboarding workflow
        active_wfs = {
            r[0]
            for r in conn.execute(
                "SELECT DISTINCT jurisdiction_id FROM agent_jobs WHERE workflow_id LIKE 'onboard:%' AND status IN ('queued', 'running')"
            ).fetchall()
        }
        # Optional population lookup if column exists
        j_cols = {r[1] for r in conn.execute("PRAGMA table_info(jurisdictions)").fetchall()}
        pop_map: Dict[str, int] = {}
        if "population" in j_cols:
            for jid_row, pop_row in conn.execute("SELECT ocd_division_id, COALESCE(population, 0) FROM jurisdictions").fetchall():
                pop_map[jid_row] = int(pop_row or 0)
    finally:
        conn.close()

    to_ack: list[int] = []

    # 1. Spawn 5-stage onboarding DAGs for jurisdiction_request items
    for jid, group in grouped_onboard.items():
        if jid in active_wfs:
            summary["skipped"] += len(group)
            continue

        demand_boost = min(20.0, max(0, len(group) - 1) * 5.0)
        pop = pop_map.get(jid, 0)
        pop_boost = 10.0 if pop >= 100_000 else (5.0 if pop >= 25_000 else 0.0)
        priority = min(98.0, 70.0 + demand_boost + pop_boost)
        name = group[0]["_norm_name"]

        if not dry_run:
            wf = enqueue_onboarding_workflow(
                db_path,
                jurisdiction_id=jid,
                jurisdiction_name=name,
                priority_score=priority,
            )
            summary["workflow_ids"].append(wf["workflow_id"])
            for req in group:
                if req.get("id") is not None:
                    to_ack.append(int(req["id"]))
        summary["workflows_enqueued"] += 1

    # 2. Spawn targeted component repair jobs for data_fix items
    for req in data_fixes:
        raw_jid = (req.get("jurisdiction_id") or "").strip()
        if not raw_jid:
            summary["skipped"] += 1
            continue
        comp = (req.get("component") or "adapter").strip().lower()
        jtype = INTAKE_COMPONENT_TO_JOB.get(comp, "agent_adapter")
        req_id = req.get("id") or "manual"

        if not dry_run:
            try:
                enqueue_swarm_job(
                    db_path,
                    job_type=jtype,
                    jurisdiction_id=raw_jid,
                    target_ref=f"intake:fix:{req_id}:{comp}",
                    priority_score=78.0,
                    payload={
                        "intake_id": req.get("id"),
                        "component": comp,
                        "details": req.get("details") or "",
                    },
                )
                if req.get("id") is not None:
                    to_ack.append(int(req["id"]))
                summary["repair_jobs_enqueued"] += 1
            except sqlite3.IntegrityError:
                summary["skipped"] += 1
        else:
            summary["repair_jobs_enqueued"] += 1

    # 3. Acknowledge queued requests back to Cloudflare D1
    if to_ack and not dry_run:
        if ack_fn is not None:
            ack_fn(to_ack)
            summary["acked_ids"] = to_ack
        elif intake_url and admin_token:
            for rid in to_ack:
                r = _requests.patch(
                    intake_url,
                    json={"id": rid, "status": "queued"},
                    headers={"Authorization": f"Bearer {admin_token}"},
                    timeout=15,
                )
                if r.ok:
                    summary["acked_ids"].append(rid)

    return summary
