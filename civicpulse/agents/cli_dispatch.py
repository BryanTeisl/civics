from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional

from civicpulse.agents.adapter_agent import make_adapter_job_handler
from civicpulse.agents.evaluator import evaluate_vote_extraction
from civicpulse.agents.job_queue import init_agent_jobs_table, run_orchestrator
from civicpulse.agents.local_runner import RunnerConfig
from civicpulse.agents.spatial_agent import make_spatial_job_handler
from civicpulse.agents.vote_agent import make_vote_job_handler

COMPONENT_TO_JOB_TYPE = {
    "roster": "agent_roster",
    "spatial": "agent_spatial",
    "adapter": "agent_adapter",
    "votes": "agent_votes",
    "briefing": "agent_briefing",
}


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
    all_handlers = {
        "agent_spatial": make_spatial_job_handler(public_dir=public_dir, dry_run=False, config=cfg),
        "agent_adapter": make_adapter_job_handler(dry_run=False, config=cfg),
        "agent_votes": make_vote_job_handler(config=cfg),
    }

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
