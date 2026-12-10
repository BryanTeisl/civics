from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import requests

VALID_STATUSES = ("queued", "running", "eval_pending", "approved", "quarantined", "dead_letter")


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def init_agent_jobs_table(db_path: Path | str) -> None:
    conn = sqlite3.connect(str(db_path))
    try:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS agent_jobs (
                job_id INTEGER PRIMARY KEY AUTOINCREMENT,
                job_type TEXT NOT NULL,
                jurisdiction_id TEXT NOT NULL,
                target_ref TEXT NOT NULL,
                priority_score REAL NOT NULL DEFAULT 50.0,
                status TEXT NOT NULL DEFAULT 'queued',
                payload_json TEXT DEFAULT '{}',
                result_json TEXT DEFAULT '{}',
                attempts INTEGER NOT NULL DEFAULT 0,
                max_attempts INTEGER NOT NULL DEFAULT 2,
                model_used TEXT DEFAULT '',
                elapsed_ms INTEGER DEFAULT 0,
                error_log TEXT DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                UNIQUE(job_type, jurisdiction_id, target_ref)
            );
            CREATE INDEX IF NOT EXISTS idx_agent_jobs_queue
                ON agent_jobs(status, priority_score DESC, created_at ASC);
            """
        )
        conn.commit()
    finally:
        conn.close()


@dataclass(frozen=True)
class QueueValuationInputs:
    open_intake_requests: int = 0
    subscriber_count: int = 0
    days_until_meeting: Optional[int] = None   # positive for upcoming agendas
    days_since_meeting: Optional[int] = None   # positive for past minutes
    doc_category: str = "council_minutes"      # council_minutes | upcoming_agenda | committee | raw_packet | structural_gap
    char_length: int = 8000
    prior_attempts: int = 0


def score_job_priority(inp: QueueValuationInputs) -> float:
    """
    Deterministic 0–100 queue valuation:
      - Demand multiplier (+0..35): resident intake requests + subscribers
      - Timeliness (+0..30): upcoming 14d agendas & recent <30d minutes
      - Document yield (+0..25): full council minutes > upcoming agendas > committee > packet
      - Cost / failure penalty (-0..30): huge packets & repeated retries
    """
    # 1. Demand (0..35)
    demand = min(25.0, inp.open_intake_requests * 10.0) + min(10.0, inp.subscriber_count * 0.5)

    # 2. Timeliness (0..30)
    timeliness = 5.0
    if inp.days_until_meeting is not None:
        if 0 <= inp.days_until_meeting <= 14:
            timeliness = 30.0
        elif 15 <= inp.days_until_meeting <= 60:
            timeliness = 18.0
    elif inp.days_since_meeting is not None:
        if inp.days_since_meeting <= 30:
            timeliness = 26.0
        elif inp.days_since_meeting <= 90:
            timeliness = 14.0
        else:
            timeliness = 4.0

    # 3. Document / Task Yield (0..25)
    yield_map = {
        "council_minutes": 25.0,
        "upcoming_agenda": 22.0,
        "structural_gap": 20.0,
        "committee": 12.0,
        "raw_packet": 6.0,
    }
    doc_yield = yield_map.get(inp.doc_category, 10.0)

    # 4. Compute cost & failure penalty (0..30)
    penalty = 0.0
    if inp.char_length > 60_000:
        penalty += 15.0
    elif inp.char_length > 25_000:
        penalty += 7.0
    penalty += min(15.0, inp.prior_attempts * 8.0)

    raw_score = 10.0 + demand + timeliness + doc_yield - penalty
    return round(max(0.0, min(100.0, raw_score)), 2)


def enqueue_job(
    db_path: Path | str,
    *,
    job_type: str,
    jurisdiction_id: str,
    target_ref: str,
    priority_score: float,
    payload: Optional[Dict[str, Any]] = None,
    max_attempts: int = 2,
) -> Optional[int]:
    init_agent_jobs_table(db_path)
    now = _now_iso()
    conn = sqlite3.connect(str(db_path))
    try:
        cur = conn.execute(
            """
            INSERT INTO agent_jobs
              (job_type, jurisdiction_id, target_ref, priority_score, status, payload_json, max_attempts, created_at, updated_at)
            VALUES (?, ?, ?, ?, 'queued', ?, ?, ?, ?)
            ON CONFLICT(job_type, jurisdiction_id, target_ref) DO UPDATE SET
              priority_score = MAX(agent_jobs.priority_score, excluded.priority_score),
              updated_at = excluded.updated_at
            WHERE agent_jobs.status = 'queued'
            """,
            (
                job_type,
                jurisdiction_id,
                target_ref,
                priority_score,
                json.dumps(payload or {}),
                max_attempts,
                now,
                now,
            ),
        )
        conn.commit()
        return cur.lastrowid if cur.rowcount > 0 else None
    finally:
        conn.close()


def ingest_d1_intake_requests(
    db_path: Path | str,
    intake_api_url: str,
    admin_token: str,
    *,
    http_get=requests.get,
    http_patch=requests.patch,
) -> int:
    """Pulls open account-free D1 intake requests into agent_jobs and marks them 'queued'."""
    headers = {"Authorization": f"Bearer {admin_token}"}
    resp = http_get(f"{intake_api_url}?status=open&limit=100", headers=headers, timeout=20)
    resp.raise_for_status()
    items = (resp.json() or {}).get("requests") or []

    count_by_jur: Dict[str, int] = {}
    for item in items:
        jid = item.get("jurisdiction_id") or ""
        count_by_jur[jid] = count_by_jur.get(jid, 0) + 1

    enqueued = 0
    for item in items:
        req_id = item["id"]
        jid = item["jurisdiction_id"]
        req_type = item.get("request_type", "jurisdiction_request")
        comp = item.get("component", "general")
        job_type = "onboard_jurisdiction" if req_type == "jurisdiction_request" else f"fix_{comp}"

        score = score_job_priority(
            QueueValuationInputs(
                open_intake_requests=count_by_jur.get(jid, 1),
                doc_category="structural_gap",
            )
        )
        enqueue_job(
            db_path,
            job_type=job_type,
            jurisdiction_id=jid,
            target_ref=f"intake:{req_id}",
            priority_score=score,
            payload=item,
        )
        http_patch(
            intake_api_url,
            headers=headers,
            json={"id": req_id, "status": "queued"},
            timeout=15,
        )
        enqueued += 1
    return enqueued


JobHandler = Callable[[Dict[str, Any]], Tuple[bool, Dict[str, Any], str]]
EvalHandler = Callable[[Dict[str, Any], Dict[str, Any]], Tuple[bool, str]]


def run_orchestrator(
    db_path: Path | str,
    *,
    handlers: Dict[str, JobHandler],
    evaluator: Optional[EvalHandler] = None,
    max_jobs: int = 10,
    max_minutes: float = 15.0,
) -> Dict[str, int]:
    """
    Pops highest-priority queued jobs within the time/count budget, executes
    their registered component handler, runs deterministic evaluation, and
    transitions each job to approved | quarantined | queued | dead_letter.
    """
    init_agent_jobs_table(db_path)
    stats = {"approved": 0, "quarantined": 0, "requeued": 0, "dead_letter": 0, "skipped_no_handler": 0}
    deadline = time.perf_counter() + (max_minutes * 60.0)

    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        _cols = {r[1] for r in conn.execute("PRAGMA table_info(agent_jobs)").fetchall()}
        _dep_guard = (
            "AND (depends_on_job_id IS NULL OR EXISTS ("
            "SELECT 1 FROM agent_jobs p WHERE p.job_id = agent_jobs.depends_on_job_id AND p.status = 'approved'"
            "))"
            if "depends_on_job_id" in _cols
            else ""
        )
        for _ in range(max_jobs):
            if time.perf_counter() >= deadline:
                break

            if not handlers:
                break
            _ph = ",".join("?" for _ in handlers)
            row = conn.execute(
                f"""
                SELECT * FROM agent_jobs
                WHERE status = 'queued' AND job_type IN ({_ph})
                {_dep_guard}
                ORDER BY priority_score DESC, job_id ASC
                LIMIT 1
                """,
                tuple(handlers.keys()),
            ).fetchone()
            if not row:
                break

            job = dict(row)
            jid = job["job_id"]
            handler = handlers.get(job["job_type"])
            if not handler:
                stats["skipped_no_handler"] += 1
                conn.execute(
                    "UPDATE agent_jobs SET status = 'quarantined', error_log = ?, updated_at = ? WHERE job_id = ?",
                    (f"No handler registered for job_type={job['job_type']}", _now_iso(), jid),
                )
                conn.commit()
                continue

            conn.execute(
                "UPDATE agent_jobs SET status = 'running', attempts = attempts + 1, updated_at = ? WHERE job_id = ?",
                (_now_iso(), jid),
            )
            conn.commit()

            t0 = time.perf_counter()
            attempts_now = int(job["attempts"]) + 1
            try:
                ok, result_data, model_used = handler(job)
                elapsed_ms = int((time.perf_counter() - t0) * 1000)

                if not ok:
                    raise RuntimeError(result_data.get("error", "Handler returned ok=False"))

                conn.execute(
                    "UPDATE agent_jobs SET status = 'eval_pending', result_json = ?, model_used = ?, elapsed_ms = ?, updated_at = ? WHERE job_id = ?",
                    (json.dumps(result_data), model_used, elapsed_ms, _now_iso(), jid),
                )
                conn.commit()

                eval_ok, eval_note = (True, "ok") if evaluator is None else evaluator(job, result_data)
                if eval_ok:
                    conn.execute(
                        "UPDATE agent_jobs SET status = 'approved', error_log = '', updated_at = ? WHERE job_id = ?",
                        (_now_iso(), jid),
                    )
                    stats["approved"] += 1
                else:
                    conn.execute(
                        "UPDATE agent_jobs SET status = 'quarantined', error_log = ?, updated_at = ? WHERE job_id = ?",
                        (eval_note[:500], _now_iso(), jid),
                    )
                    stats["quarantined"] += 1
                conn.commit()

            except Exception as exc:
                elapsed_ms = int((time.perf_counter() - t0) * 1000)
                if attempts_now >= int(job["max_attempts"]):
                    next_status = "dead_letter"
                    stats["dead_letter"] += 1
                else:
                    next_status = "queued"
                    stats["requeued"] += 1
                conn.execute(
                    "UPDATE agent_jobs SET status = ?, elapsed_ms = ?, error_log = ?, updated_at = ? WHERE job_id = ?",
                    (next_status, elapsed_ms, f"{type(exc).__name__}: {exc}"[:500], _now_iso(), jid),
                )
                conn.commit()
    finally:
        conn.close()

    return stats
