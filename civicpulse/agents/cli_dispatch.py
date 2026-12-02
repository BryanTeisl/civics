from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from civicpulse.agents.adapter_agent import make_adapter_job_handler
from civicpulse.agents.briefing_agent import make_briefing_job_handler
from civicpulse.agents.evaluator import evaluate_vote_extraction
from civicpulse.agents.job_queue import init_agent_jobs_table, run_orchestrator
from civicpulse.agents.local_runner import RunnerConfig
from civicpulse.agents.roster_agent import make_roster_job_handler
from civicpulse.agents.spatial_agent import make_spatial_job_handler
from civicpulse.agents.vote_agent import make_vote_job_handler

COMPONENT_TO_JOB_TYPE = {
    "roster": "agent_roster",
    "spatial": "agent_spatial",
    "adapter": "agent_adapter",
    "votes": "agent_votes",
    "briefing": "agent_briefing",
}


def hydrate_job_payload(db_path: Path | str, job: Dict[str, Any]) -> Dict[str, Any]:
    """Enriches a queued agent_jobs row with live SQLite context before execution."""
    payload = json.loads(job.get("payload_json") or "{}")
    jid = job["jurisdiction_id"]
    jtype = job["job_type"]

    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        j_cols = {r[1] for r in conn.execute("PRAGMA table_info(jurisdictions)").fetchall()}
        sel_cols = ["name", "portal_url", "adapter_type"]
        if "roster_url" in j_cols:
            sel_cols.append("roster_url")

        jrow = conn.execute(
            f"SELECT {', '.join(sel_cols)} FROM jurisdictions WHERE ocd_division_id = ?",
            (jid,),
        ).fetchone()
        if jrow:
            payload.setdefault("jurisdiction_name", jrow["name"])
            payload.setdefault("portal_url", jrow["portal_url"] or "")
            payload.setdefault("adapter_type", jrow["adapter_type"] or "")
            if "roster_url" in jrow.keys() and jrow["roster_url"]:
                payload.setdefault("roster_url", jrow["roster_url"])

        if jtype == "agent_adapter":
            payload.setdefault("landing_url", payload.get("portal_url", ""))

        elif jtype == "agent_spatial":
            if not payload.get("sqlite_districts"):
                rows = conn.execute(
                    "SELECT DISTINCT district FROM entities WHERE jurisdiction_id = ? AND active = 1 AND district IS NOT NULL",
                    (jid,),
                ).fetchall()
                payload["sqlite_districts"] = [
                    r["district"] for r in rows if r["district"] and "at-large" not in r["district"].lower()
                ]

        elif jtype == "agent_votes":
            if not payload.get("active_entities"):
                ents = conn.execute(
                    "SELECT ocd_person_id, name, active FROM entities WHERE jurisdiction_id = ? AND active = 1",
                    (jid,),
                ).fetchall()
                payload["active_entities"] = [dict(e) for e in ents]
            if not payload.get("raw_text"):
                doc = conn.execute(
                    """
                    SELECT doc_id, title, raw_text FROM documents
                    WHERE jurisdiction_id = ? AND status = 'pending'
                      AND LOWER(doc_type) = 'minutes' AND LENGTH(COALESCE(raw_text, '')) >= 200
                    ORDER BY meeting_date DESC, doc_id DESC
                    LIMIT 1
                    """,
                    (jid,),
                ).fetchone()
                if doc:
                    payload["doc_id"] = doc["doc_id"]
                    payload["title"] = doc["title"] or ""
                    payload["raw_text"] = doc["raw_text"] or ""

        elif jtype == "agent_roster":
            if not payload.get("existing_entities"):
                ents = conn.execute(
                    "SELECT ocd_person_id, name, role, district, email, phone, website_url, active FROM entities WHERE jurisdiction_id = ?",
                    (jid,),
                ).fetchall()
                payload["existing_entities"] = [dict(e) for e in ents]
            if not payload.get("source_text") and not payload.get("roster_url"):
                doc = conn.execute(
                    """
                    SELECT raw_text FROM documents
                    WHERE jurisdiction_id = ? AND LENGTH(COALESCE(raw_text, '')) >= 100
                    ORDER BY meeting_date DESC, doc_id DESC
                    LIMIT 1
                    """,
                    (jid,),
                ).fetchone()
                if doc:
                    payload["source_text"] = doc["raw_text"] or ""

        elif jtype == "agent_briefing":
            if not payload.get("historical_events"):
                evs = conn.execute(
                    """
                    SELECT event_id, meeting_date, title, outcome, topic
                    FROM events
                    WHERE jurisdiction_id = ?
                    ORDER BY meeting_date DESC
                    LIMIT 30
                    """,
                    (jid,),
                ).fetchall()
                payload["historical_events"] = [dict(e) for e in evs]
    finally:
        conn.close()

    hydrated = dict(job)
    hydrated["payload_json"] = json.dumps(payload)
    return hydrated


def _wrap_with_hydration(db_path: Path | str, handler: Callable[[Dict[str, Any]], Tuple[bool, Dict[str, Any], str]]):
    def _wrapped(job: Dict[str, Any]) -> Tuple[bool, Dict[str, Any], str]:
        return handler(hydrate_job_payload(db_path, job))
    return _wrapped


def preview_agent_queue(
    db_path: Path | str,
    *,
    component: str = "all",
    only_gaps: bool = True,
    limit: int = 20,
) -> List[Dict[str, Any]]:
    """Returns queued jobs matching the component/gap filter without mutating SQLite."""
    init_agent_jobs_table(db_path)
    clauses = ["status = 'queued'"]
    params: List[Any] = []

    if component != "all":
        jt = COMPONENT_TO_JOB_TYPE.get(component)
        if not jt:
            raise ValueError(f"Unknown component: {component}")
        clauses.append("job_type = ?")
        params.append(jt)

    if only_gaps:
        clauses.append("target_ref LIKE 'gap:%'")

    params.append(limit)
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            f"""
            SELECT job_id, priority_score, job_type, jurisdiction_id, target_ref, payload_json
            FROM agent_jobs
            WHERE {' AND '.join(clauses)}
            ORDER BY priority_score DESC, job_id ASC
            LIMIT ?
            """,
            params,
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def run_agent_cli(
    *,
    db_path: str,
    component: str = "all",
    only_gaps: bool = False,
    dry_run: bool = False,
    limit: int = 5,
    max_minutes: float = 10.0,
    profile: Optional[str] = None,
    public_dir: Path = Path("public"),
) -> Dict[str, Any]:
    """Unified entrypoint for `python -m civicpulse.cli agent ...`."""
    planned = preview_agent_queue(
        db_path,
        component=component,
        only_gaps=only_gaps,
        limit=limit,
    )

    if dry_run:
        print(f"[AGENT][DRY-RUN] {len(planned)} queued job(s) matched (component={component}, only_gaps={only_gaps}):")
        for job in planned:
            short_jur = job["jurisdiction_id"].split(":")[-1]
            print(
                f"  #{job['job_id']:3d} | score={job['priority_score']:5.1f} | "
                f"{job['job_type']:14s} | {short_jur:18s} | {job['target_ref']}"
            )
        return {"dry_run": True, "matched": len(planned), "jobs": planned}

    cfg = RunnerConfig.from_env(profile)
    raw_handlers = {
        "agent_roster": make_roster_job_handler(db_path=db_path, dry_run=False, config=cfg),
        "agent_spatial": make_spatial_job_handler(public_dir=public_dir, dry_run=False, config=cfg),
        "agent_adapter": make_adapter_job_handler(dry_run=False, config=cfg),
        "agent_votes": make_vote_job_handler(config=cfg),
        "agent_briefing": make_briefing_job_handler(out_dir=public_dir / "data" / "briefings", dry_run=False, config=cfg),
    }
    all_handlers = {k: _wrap_with_hydration(db_path, fn) for k, fn in raw_handlers.items()}

    if component != "all":
        jt = COMPONENT_TO_JOB_TYPE[component]
        active_handlers = {jt: all_handlers[jt]} if jt in all_handlers else {}
    else:
        active_handlers = all_handlers

    def _dispatch_eval(job: Dict[str, Any], result_data: Dict[str, Any]):
        if job.get("job_type") == "agent_votes":
            return evaluate_vote_extraction(job, result_data)
        return True, "ok"

    stats = run_orchestrator(
        db_path,
        handlers=active_handlers,
        evaluator=_dispatch_eval,
        max_jobs=limit,
        max_minutes=max_minutes,
    )
    print(f"[AGENT] Orchestrator complete ({cfg.model}): {json.dumps(stats)}")
    return {"dry_run": False, "model": cfg.model, "stats": stats}
