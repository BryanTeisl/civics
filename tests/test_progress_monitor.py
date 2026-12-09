from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3

from civicpulse.pipeline.progress_monitor import (
    ProgressHeartbeat,
    ensure_heartbeat_table,
    get_progress_snapshot,
)


def test_progress_heartbeat_records_and_detects_stalls(tmp_path: Path):
    db = tmp_path / "hb.db"
    ensure_heartbeat_table(db)

    with ProgressHeartbeat("minutes_worker", db_path=db, total_items=3, interval_sec=60.0) as hb:
        hb.update("ollama_inference", detail="doc_id=42", current_idx=2)
        snap = get_progress_snapshot(db, stall_threshold_sec=30.0)
        assert len(snap["workers"]) == 1
        w = snap["workers"][0]
        assert w["status"] == "running"
        assert w["stage"] == "ollama_inference"
        assert w["progress"] == "2/3"

        # Simulate a stale heartbeat (>30s old) while still marked running
        stale_ts = (datetime.now(timezone.utc) - timedelta(seconds=90)).isoformat()
        conn = sqlite3.connect(str(db))
        conn.execute("UPDATE worker_heartbeats SET last_heartbeat_at = ?", (stale_ts,))
        conn.commit()
        conn.close()

        stalled_snap = get_progress_snapshot(db, stall_threshold_sec=30.0)
        assert stalled_snap["workers"][0]["status"] == "STALLED"

    # Exiting context marks worker idle
    done_snap = get_progress_snapshot(db)
    assert done_snap["workers"][0]["status"] == "idle"
