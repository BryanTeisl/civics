from __future__ import annotations

import json
import sqlite3
import subprocess
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional


def ensure_heartbeat_table(db_path: Path | str = "core_civic.db") -> None:
    conn = sqlite3.connect(str(db_path), timeout=10.0)
    try:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS worker_heartbeats (
                worker_name TEXT PRIMARY KEY,
                pid INTEGER,
                stage TEXT NOT NULL,
                detail TEXT DEFAULT '',
                current_idx INTEGER DEFAULT 0,
                total_items INTEGER DEFAULT 0,
                started_at TEXT NOT NULL,
                last_heartbeat_at TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'running'
            )
            """
        )
        conn.commit()
    finally:
        conn.close()


class ProgressHeartbeat:
    """Writes live stage & periodic heartbeat timestamps to SQLite so external monitors can detect hangs."""

    def __init__(
        self,
        worker_name: str,
        *,
        db_path: Path | str = "core_civic.db",
        total_items: int = 0,
        interval_sec: float = 10.0,
    ) -> None:
        self.worker_name = worker_name
        self.db_path = str(db_path)
        self.total_items = total_items
        self.interval_sec = interval_sec
        self.current_idx = 0
        self.stage = "initializing"
        self.detail = ""
        self.started_at = datetime.now(timezone.utc).isoformat()
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def _write(self, status: str = "running") -> None:
        now = datetime.now(timezone.utc).isoformat()
        try:
            conn = sqlite3.connect(self.db_path, timeout=5.0)
            try:
                conn.execute(
                    """
                    INSERT INTO worker_heartbeats
                        (worker_name, pid, stage, detail, current_idx, total_items, started_at, last_heartbeat_at, status)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(worker_name) DO UPDATE SET
                        pid = excluded.pid,
                        stage = excluded.stage,
                        detail = excluded.detail,
                        current_idx = excluded.current_idx,
                        total_items = excluded.total_items,
                        started_at = excluded.started_at,
                        last_heartbeat_at = excluded.last_heartbeat_at,
                        status = excluded.status
                    """,
                    (
                        self.worker_name,
                        None,
                        self.stage,
                        self.detail,
                        self.current_idx,
                        self.total_items,
                        self.started_at,
                        now,
                        status,
                    ),
                )
                conn.commit()
            finally:
                conn.close()
        except Exception:
            pass

    def update(
        self,
        stage: str,
        *,
        detail: str = "",
        current_idx: Optional[int] = None,
        total_items: Optional[int] = None,
    ) -> None:
        with self._lock:
            self.stage = stage
            self.detail = detail
            if current_idx is not None:
                self.current_idx = current_idx
            if total_items is not None:
                self.total_items = total_items
        self._write("running")

    def _loop(self) -> None:
        while not self._stop.wait(self.interval_sec):
            with self._lock:
                pass
            self._write("running")

    def __enter__(self) -> "ProgressHeartbeat":
        ensure_heartbeat_table(self.db_path)
        self._write("running")
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=1.0)
        final_status = "failed" if exc_type else "idle"
        self._write(final_status)


def get_ollama_ps_summary() -> str:
    try:
        out = subprocess.check_output(["ollama", "ps"], stderr=subprocess.DEVNULL, text=True, timeout=3)
        lines = [ln.strip() for ln in out.strip().splitlines() if ln.strip()]
        if len(lines) <= 1:
            return "idle (no model loaded)"
        return " | ".join(lines[1:])
    except Exception:
        return "unavailable"


def get_progress_snapshot(db_path: Path | str = "core_civic.db", stall_threshold_sec: float = 45.0) -> Dict[str, Any]:
    ensure_heartbeat_table(db_path)
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5.0)
    conn.row_factory = sqlite3.Row
    now = datetime.now(timezone.utc)
    workers = []
    try:
        for r in conn.execute("SELECT * FROM worker_heartbeats ORDER BY last_heartbeat_at DESC").fetchall():
            last_dt = datetime.fromisoformat(r["last_heartbeat_at"])
            start_dt = datetime.fromisoformat(r["started_at"])
            age_sec = max(0.0, (now - last_dt).total_seconds())
            elapsed_sec = max(0.0, (now - start_dt).total_seconds())
            stalled = r["status"] == "running" and age_sec > stall_threshold_sec
            workers.append(
                {
                    "worker_name": r["worker_name"],
                    "status": "STALLED" if stalled else r["status"],
                    "stage": r["stage"],
                    "detail": r["detail"],
                    "progress": f"{r['current_idx']}/{r['total_items']}",
                    "elapsed_sec": round(elapsed_sec, 1),
                    "heartbeat_age_sec": round(age_sec, 1),
                }
            )
        doc_counts = {}
        has_docs = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='documents'"
        ).fetchone()
        if has_docs:
            doc_counts = dict(
                conn.execute(
                    "SELECT status, COUNT(*) FROM documents WHERE LOWER(doc_type)='minutes' GROUP BY status"
                ).fetchall()
            )
        job_counts = {}
        has_jobs = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='agent_jobs'"
        ).fetchone()
        if has_jobs:
            job_counts = dict(
                conn.execute("SELECT status, COUNT(*) FROM agent_jobs GROUP BY status").fetchall()
            )
    finally:
        conn.close()

    return {
        "checked_at": now.strftime("%H:%M:%S UTC"),
        "ollama": get_ollama_ps_summary(),
        "workers": workers,
        "minutes_queue": doc_counts,
        "agent_jobs": job_counts,
    }


def watch_progress(db_path: Path | str = "core_civic.db", interval_sec: float = 3.0, once: bool = False) -> None:
    while True:
        snap = get_progress_snapshot(db_path)
        print(f"\n=== CivicPulse Live Progress ({snap['checked_at']}) ===")
        print(f"Ollama : {snap['ollama']}")
        print(f"Minutes: {json.dumps(snap['minutes_queue'])} | Swarm Jobs: {json.dumps(snap['agent_jobs'])}")
        if not snap["workers"]:
            print("Workers: (none recorded yet)")
        for w in snap["workers"]:
            flag = " [!!! STALLED !!!]" if w["status"] == "STALLED" else ""
            print(
                f"  - {w['worker_name']:14s} | {w['status']:7s} | [{w['progress']}] "
                f"stage={w['stage']} ({w['elapsed_sec']}s elapsed, hb_age={w['heartbeat_age_sec']}s) "
                f"{w['detail']}{flag}"
            )
        if once:
            break
        time.sleep(interval_sec)
