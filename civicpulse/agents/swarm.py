from __future__ import annotations

import json
import sqlite3
from civicpulse.pipeline.progress_monitor import ProgressHeartbeat
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from civicpulse.agents.job_queue import init_agent_jobs_table

LLM_JOB_TYPES = frozenset({
    "agent_adapter",
    "agent_roster",
    "agent_spatial",
    "agent_votes",
    "agent_briefing",
})

TERMINAL_SUCCESS = frozenset({"approved", "done"})
TERMINAL_FAILURE = frozenset({"failed", "quarantined", "dead_letter", "needs_review", "blocked"})

JobHandler = Callable[[Dict[str, Any]], Tuple[bool, Dict[str, Any], str]]
EvalHandler = Callable[[Dict[str, Any], Dict[str, Any]], Tuple[bool, str]]


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def connect_swarm_db(db_path: Path | str, timeout: float = 10.0) -> sqlite3.Connection:
    """Opens a SQLite connection configured for safe multi-worker swarm access."""
    conn = sqlite3.connect(str(db_path), timeout=timeout, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA busy_timeout=5000;")
    return conn


def ensure_swarm_schema(db_path: Path | str) -> None:
    """Safely adds DAG workflow & concurrency columns to agent_jobs without breaking existing callers."""
    init_agent_jobs_table(db_path)
    conn = connect_swarm_db(db_path)
    try:
        existing = {r[1] for r in conn.execute("PRAGMA table_info(agent_jobs)").fetchall()}
        additions = [
            ("workflow_id", "TEXT"),
            ("parent_job_id", "INTEGER"),
            ("depends_on_job_id", "INTEGER"),
            ("handoff_depth", "INTEGER DEFAULT 0"),
            ("requires_llm", "INTEGER DEFAULT 0"),
        ]
        for col, col_def in additions:
            if col not in existing:
                conn.execute(f"ALTER TABLE agent_jobs ADD COLUMN {col} {col_def};")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_agent_jobs_workflow ON agent_jobs(workflow_id, status);"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_agent_jobs_deps ON agent_jobs(status, depends_on_job_id, priority_score DESC);"
        )
    finally:
        conn.close()


def enqueue_swarm_job(
    db_path: Path | str,
    *,
    job_type: str,
    jurisdiction_id: str,
    target_ref: str,
    priority_score: float = 50.0,
    payload: Optional[Dict[str, Any]] = None,
    workflow_id: Optional[str] = None,
    parent_job_id: Optional[int] = None,
    depends_on_job_id: Optional[int] = None,
    handoff_depth: int = 0,
    requires_llm: Optional[bool] = None,
    max_attempts: int = 2,
) -> int:
    """Inserts a workflow-aware job into agent_jobs and returns its job_id."""
    ensure_swarm_schema(db_path)
    llm_flag = int(job_type in LLM_JOB_TYPES if requires_llm is None else requires_llm)
    now = _utc_now()
    conn = connect_swarm_db(db_path)
    try:
        cur = conn.execute(
            """
            INSERT INTO agent_jobs (
                job_type, jurisdiction_id, target_ref, priority_score, status,
                payload_json, attempts, max_attempts, created_at, updated_at,
                workflow_id, parent_job_id, depends_on_job_id, handoff_depth, requires_llm
            ) VALUES (?, ?, ?, ?, 'queued', ?, 0, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                job_type,
                jurisdiction_id,
                target_ref,
                float(priority_score),
                json.dumps(payload or {}),
                int(max_attempts),
                now,
                now,
                workflow_id,
                parent_job_id,
                depends_on_job_id,
                int(handoff_depth),
                llm_flag,
            ),
        )
        return int(cur.lastrowid)
    finally:
        conn.close()


def enqueue_onboarding_workflow(
    db_path: Path | str,
    *,
    jurisdiction_id: str,
    jurisdiction_name: str,
    state: str = "CO",
    landing_url: str = "",
    priority_score: float = 80.0,
    workflow_id: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Queues a 4-stage onboarding DAG for a new constituency:
      1. agent_scout (I/O) -> discovers portal/roster URLs
      2. agent_adapter (LLM-guarded) -> classifies vendor & proposes adapter config
      3. agent_roster + agent_spatial (LLM-guarded, parallelizable after adapter)
      4. agent_parity_gate (I/O) -> verifies dual-layer internal gate before activation
    """
    ensure_swarm_schema(db_path)
    slug = jurisdiction_id.split(":")[-1]
    wf_id = workflow_id or f"onboard:{slug}:{uuid.uuid4().hex[:8]}"

    base_payload = {
        "jurisdiction_id": jurisdiction_id,
        "jurisdiction_name": jurisdiction_name,
        "state": state,
        "landing_url": landing_url,
        "workflow_id": wf_id,
    }

    scout_id = enqueue_swarm_job(
        db_path,
        job_type="agent_scout",
        jurisdiction_id=jurisdiction_id,
        target_ref=f"{wf_id}:scout",
        priority_score=priority_score,
        payload=base_payload,
        workflow_id=wf_id,
        requires_llm=False,
    )
    adapter_id = enqueue_swarm_job(
        db_path,
        job_type="agent_adapter",
        jurisdiction_id=jurisdiction_id,
        target_ref=f"{wf_id}:adapter",
        priority_score=priority_score - 1.0,
        payload=base_payload,
        workflow_id=wf_id,
        parent_job_id=scout_id,
        depends_on_job_id=scout_id,
        requires_llm=True,
    )
    roster_id = enqueue_swarm_job(
        db_path,
        job_type="agent_roster",
        jurisdiction_id=jurisdiction_id,
        target_ref=f"{wf_id}:roster",
        priority_score=priority_score - 2.0,
        payload=base_payload,
        workflow_id=wf_id,
        parent_job_id=adapter_id,
        depends_on_job_id=adapter_id,
        requires_llm=True,
    )
    spatial_id = enqueue_swarm_job(
        db_path,
        job_type="agent_spatial",
        jurisdiction_id=jurisdiction_id,
        target_ref=f"{wf_id}:spatial",
        priority_score=priority_score - 2.0,
        payload=base_payload,
        workflow_id=wf_id,
        parent_job_id=adapter_id,
        depends_on_job_id=adapter_id,
        requires_llm=True,
    )
    gate_id = enqueue_swarm_job(
        db_path,
        job_type="agent_parity_gate",
        jurisdiction_id=jurisdiction_id,
        target_ref=f"{wf_id}:parity_gate",
        priority_score=priority_score - 3.0,
        payload={
            **base_payload,
            "required_job_ids": [scout_id, adapter_id, roster_id, spatial_id],
        },
        workflow_id=wf_id,
        parent_job_id=roster_id,
        depends_on_job_id=roster_id,
        requires_llm=False,
    )

    return {
        "workflow_id": wf_id,
        "jurisdiction_id": jurisdiction_id,
        "job_ids": {
            "scout": scout_id,
            "adapter": adapter_id,
            "roster": roster_id,
            "spatial": spatial_id,
            "parity_gate": gate_id,
        },
    }


def _merge_parent_handoff(conn: sqlite3.Connection, job: Dict[str, Any]) -> Dict[str, Any]:
    """Copies structured handoff fields from a completed parent job into the child's payload."""
    dep_id = job.get("depends_on_job_id")
    if not dep_id:
        return job

    parent = conn.execute(
        "SELECT result_json FROM agent_jobs WHERE job_id = ?",
        (dep_id,),
    ).fetchone()
    if not parent or not parent["result_json"]:
        return job

    try:
        parent_res = json.loads(parent["result_json"])
        payload = json.loads(job.get("payload_json") or "{}")
    except Exception:
        return job

    if isinstance(parent_res, dict):
        # Parent-resolved portal/adapter discoveries supersede initial seed values
        for src_key, dst_key in [
            ("landing_url", "landing_url"),
            ("portal_url", "portal_url"),
            ("proposed_portal_url", "portal_url"),
            ("detected_adapter", "adapter_type"),
            ("proposed_adapter_type", "adapter_type"),
        ]:
            val = parent_res.get(src_key)
            if val:
                if payload.get(dst_key) and payload.get(dst_key) != val:
                    payload.setdefault(f"seed_{dst_key}", payload[dst_key])
                payload[dst_key] = val

        # Preserve explicit roster/district overrides unless missing
        for src_key, dst_key in [
            ("roster_url", "roster_url"),
            ("sqlite_districts", "sqlite_districts"),
        ]:
            val = parent_res.get(src_key)
            if val and not payload.get(dst_key):
                payload[dst_key] = val
        payload["parent_result"] = parent_res

    updated = dict(job)
    updated["payload_json"] = json.dumps(payload)
    return updated


def propagate_blocked_jobs(db_path: Path | str) -> int:
    """Marks queued jobs as 'blocked' if their upstream dependency terminated in failure."""
    ensure_swarm_schema(db_path)
    conn = connect_swarm_db(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE;")
        now = _utc_now()
        placeholders = ",".join("?" for _ in TERMINAL_FAILURE)
        cur = conn.execute(
            f"""
            UPDATE agent_jobs
            SET status = 'blocked',
                error_log = COALESCE(error_log, '') || ' [BLOCKED] Upstream dependency failed.',
                updated_at = ?
            WHERE status = 'queued'
              AND depends_on_job_id IS NOT NULL
              AND depends_on_job_id IN (
                  SELECT job_id FROM agent_jobs WHERE status IN ({placeholders})
              )
            """,
            (now, *TERMINAL_FAILURE),
        )
        conn.execute("COMMIT;")
        return int(cur.rowcount)
    except Exception:
        conn.execute("ROLLBACK;")
        raise
    finally:
        conn.close()


def claim_next_ready_job(
    db_path: Path | str,
    *,
    allowed_job_types: Optional[Sequence[str]] = None,
    only_gaps: bool = False,
    workflow_id: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Atomically claims the highest-priority queued job whose upstream dependencies are satisfied."""
    ensure_swarm_schema(db_path)
    conn = connect_swarm_db(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE;")
        clauses = ["j.status = 'queued'"]
        params: List[Any] = []

        if allowed_job_types:
            ph = ",".join("?" for _ in allowed_job_types)
            clauses.append(f"j.job_type IN ({ph})")
            params.extend(allowed_job_types)
        if only_gaps:
            clauses.append("j.target_ref LIKE 'gap:%'")
        if workflow_id:
            clauses.append("j.workflow_id = ?")
            params.append(workflow_id)

        # Dependency must be NULL or in TERMINAL_SUCCESS
        ok_ph = ",".join("?" for _ in TERMINAL_SUCCESS)
        clauses.append(
            f"(j.depends_on_job_id IS NULL OR EXISTS ("
            f"SELECT 1 FROM agent_jobs p WHERE p.job_id = j.depends_on_job_id AND p.status IN ({ok_ph})"
            f"))"
        )
        params.extend(TERMINAL_SUCCESS)

        rows = conn.execute(
            f"""
            SELECT j.*
            FROM agent_jobs j
            WHERE {' AND '.join(clauses)}
            ORDER BY j.priority_score DESC, j.job_id ASC
            LIMIT 25
            """,
            params,
        ).fetchall()

        chosen: Optional[Dict[str, Any]] = None
        for row in rows:
            job = dict(row)
            # If this is a fan-in gate with required_job_ids, confirm all are terminal-success
            payload = json.loads(job.get("payload_json") or "{}")
            req_ids = payload.get("required_job_ids") or []
            if req_ids:
                req_ph = ",".join("?" for _ in req_ids)
                statuses = [
                    r[0]
                    for r in conn.execute(
                        f"SELECT status FROM agent_jobs WHERE job_id IN ({req_ph})",
                        req_ids,
                    ).fetchall()
                ]
                if any(s in TERMINAL_FAILURE for s in statuses):
                    conn.execute(
                        "UPDATE agent_jobs SET status='blocked', error_log='Fan-in dependency failed', updated_at=? WHERE job_id=?",
                        (_utc_now(), job["job_id"]),
                    )
                    continue
                if len(statuses) != len(req_ids) or not all(s in TERMINAL_SUCCESS for s in statuses):
                    continue
            chosen = job
            break

        if not chosen:
            conn.execute("COMMIT;")
            return None

        now = _utc_now()
        cur = conn.execute(
            """
            UPDATE agent_jobs
            SET status = 'running',
                attempts = COALESCE(attempts, 0) + 1,
                updated_at = ?
            WHERE job_id = ? AND status = 'queued'
            """,
            (now, chosen["job_id"]),
        )
        if cur.rowcount != 1:
            conn.execute("COMMIT;")
            return None

        chosen["status"] = "running"
        chosen["attempts"] = int(chosen.get("attempts") or 0) + 1
        hydrated = _merge_parent_handoff(conn, chosen)
        conn.execute("COMMIT;")
        return hydrated
    except Exception:
        conn.execute("ROLLBACK;")
        raise
    finally:
        conn.close()


def _finish_job(
    db_path: Path | str,
    *,
    job_id: int,
    status: str,
    result_data: Dict[str, Any],
    model_used: str,
    elapsed_ms: int,
    error_log: str = "",
) -> None:
    conn = connect_swarm_db(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE;")
        conn.execute(
            """
            UPDATE agent_jobs
            SET status = ?,
                result_json = ?,
                model_used = ?,
                elapsed_ms = ?,
                error_log = ?,
                updated_at = ?
            WHERE job_id = ?
            """,
            (
                status,
                json.dumps(result_data or {}),
                model_used or "",
                int(elapsed_ms),
                error_log or "",
                _utc_now(),
                int(job_id),
            ),
        )
        conn.execute("COMMIT;")
    except Exception:
        conn.execute("ROLLBACK;")
        raise
    finally:
        conn.close()


def run_swarm_cycle(
    db_path: Path | str,
    *,
    handlers: Dict[str, JobHandler],
    evaluator: Optional[EvalHandler] = None,
    max_jobs: int = 10,
    max_minutes: float = 10.0,
    io_workers: int = 4,
    max_llm_concurrency: int = 1,
    max_handoff_depth: int = 2,
    only_gaps: bool = False,
    workflow_id: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Executes ready jobs from agent_jobs using a bounded worker pool:
    - Deterministic I/O jobs run up to `io_workers` concurrently.
    - LLM jobs (`requires_llm=1` or in LLM_JOB_TYPES) acquire `llm_sem` so Laptop B's
      4 GB Quadro T2000 never runs more than `max_llm_concurrency` (default 1) at once.
    """
    ensure_swarm_schema(db_path)
    allowed_types = list(handlers.keys())
    deadline = time.monotonic() + (max_minutes * 60.0)
    llm_sem = threading.Semaphore(max(1, int(max_llm_concurrency)))

    stats: Dict[str, Any] = {
        "claimed": 0,
        "approved": 0,
        "quarantined": 0,
        "dead_letter": 0,
        "blocked": 0,
        "needs_review": 0,
    }
    stats_lock = threading.Lock()

    def _execute_one(job: Dict[str, Any]) -> None:
        jtype = job["job_type"]
        jid = job["job_id"]
        depth = int(job.get("handoff_depth") or 0)
        needs_llm = bool(job.get("requires_llm")) or (jtype in LLM_JOB_TYPES)

        if depth > max_handoff_depth:
            _finish_job(
                db_path,
                job_id=jid,
                status="needs_review",
                result_data={"reason": f"Exceeded max_handoff_depth={max_handoff_depth}"},
                model_used="",
                elapsed_ms=0,
                error_log=f"Handoff depth {depth} exceeds cap {max_handoff_depth}",
            )
            with stats_lock:
                stats["needs_review"] += 1
            return

        handler = handlers.get(jtype)
        if not handler:
            _finish_job(
                db_path,
                job_id=jid,
                status="needs_review",
                result_data={},
                model_used="",
                elapsed_ms=0,
                error_log=f"No handler registered for {jtype}",
            )
            with stats_lock:
                stats["needs_review"] += 1
            return

        t0 = time.monotonic()
        try:
            if needs_llm:
                with llm_sem:
                    ok, result_data, model_used = handler(job)
            else:
                ok, result_data, model_used = handler(job)
            elapsed_ms = int((time.monotonic() - t0) * 1000)
        except Exception as exc:
            elapsed_ms = int((time.monotonic() - t0) * 1000)
            max_att = int(job.get("max_attempts") or 2)
            next_status = "dead_letter" if int(job.get("attempts") or 1) >= max_att else "queued"
            _finish_job(
                db_path,
                job_id=jid,
                status=next_status,
                result_data={"exception": str(exc)},
                model_used="",
                elapsed_ms=elapsed_ms,
                error_log=f"{type(exc).__name__}: {exc}",
            )
            if next_status == "dead_letter":
                with stats_lock:
                    stats["dead_letter"] += 1
            return

        if not ok:
            max_att = int(job.get("max_attempts") or 2)
            next_status = "dead_letter" if int(job.get("attempts") or 1) >= max_att else "queued"
            _finish_job(
                db_path,
                job_id=jid,
                status=next_status,
                result_data=result_data,
                model_used=model_used,
                elapsed_ms=elapsed_ms,
                error_log=str((result_data or {}).get("error") or "Handler returned ok=False"),
            )
            if next_status == "dead_letter":
                with stats_lock:
                    stats["dead_letter"] += 1
            return

        if evaluator is not None:
            eval_ok, eval_reason = evaluator(job, result_data)
            if not eval_ok:
                _finish_job(
                    db_path,
                    job_id=jid,
                    status="quarantined",
                    result_data=result_data,
                    model_used=model_used,
                    elapsed_ms=elapsed_ms,
                    error_log=eval_reason,
                )
                with stats_lock:
                    stats["quarantined"] += 1
                return

        _finish_job(
            db_path,
            job_id=jid,
            status="approved",
            result_data=result_data,
            model_used=model_used,
            elapsed_ms=elapsed_ms,
        )
        with stats_lock:
            stats["approved"] += 1

    active_futures = set()
    with ThreadPoolExecutor(max_workers=max(1, int(io_workers))) as pool:
        while time.monotonic() < deadline:
            stats["blocked"] += propagate_blocked_jobs(db_path)

            while len(active_futures) < io_workers and stats["claimed"] < max_jobs and time.monotonic() < deadline:
                job = claim_next_ready_job(
                    db_path,
                    allowed_job_types=allowed_types,
                    only_gaps=only_gaps,
                    workflow_id=workflow_id,
                )
                if not job:
                    break
                stats["claimed"] += 1
                active_futures.add(pool.submit(_execute_one, job))

            if not active_futures:
                break

            done, active_futures = wait(active_futures, timeout=0.5, return_when=FIRST_COMPLETED)
            for fut in done:
                fut.result()

        # Drain any in-flight futures cleanly
        for fut in active_futures:
            fut.result()

    stats["blocked"] += propagate_blocked_jobs(db_path)
    return stats
