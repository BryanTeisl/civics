from __future__ import annotations

import json
import os
import sqlite3
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import ops_admin  # noqa: E402
from civicpulse.pipeline.failure_triage import triage_failures  # noqa: E402
from civicpulse.pipeline.health_monitor import dispatch_notifications, evaluate_health  # noqa: E402
from civicpulse.pipeline.watcher import should_skip_circuit_breaker  # noqa: E402
from civicpulse.pipeline.worker import prioritize_pending_documents  # noqa: E402


def test_prioritize_pending_documents_prefers_recent_and_caps_backfill() -> None:
    docs = [
        # 4 old Sterling backfill docs
        {"doc_id": 1, "jurisdiction_id": "co:sterling", "meeting_date": "2026-07-01"},
        {"doc_id": 2, "jurisdiction_id": "co:sterling", "meeting_date": "2026-06-15"},
        {"doc_id": 3, "jurisdiction_id": "co:sterling", "meeting_date": "2026-06-01"},
        {"doc_id": 4, "jurisdiction_id": "co:sterling", "meeting_date": "2026-05-15"},
        # 2 old Greeley backfill docs
        {"doc_id": 5, "jurisdiction_id": "co:greeley", "meeting_date": "2026-07-10"},
        {"doc_id": 6, "jurisdiction_id": "co:greeley", "meeting_date": "2026-06-20"},
        # 2 fresh Denver docs (within 30 days of 2026-12-20)
        {"doc_id": 7, "jurisdiction_id": "co:denver", "meeting_date": "2026-12-15"},
        {"doc_id": 8, "jurisdiction_id": "co:denver", "meeting_date": "2026-12-10"},
    ]

    picked = prioritize_pending_documents(
        docs, limit=6, recent_days=30, max_backfill_per_jur=2, today_iso="2026-12-20"
    )
    picked_ids = [d["doc_id"] for d in picked]
    # Fresh Denver docs MUST be first
    assert picked_ids[:2] == [7, 8]
    # Remaining 4 slots interleaved 2 Sterling + 2 Greeley (Sterling doesn't starve Greeley)
    assert picked_ids[2:] == [1, 5, 2, 6]


def test_watcher_circuit_breaker_exponential_backoff() -> None:
    now = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
    recent_poll = (now - timedelta(hours=12)).strftime("%Y-%m-%dT%H:%M:%SZ")
    old_poll = (now - timedelta(days=5)).strftime("%Y-%m-%dT%H:%M:%SZ")

    # < 3 consecutive failures -> never skipped
    assert should_skip_circuit_breaker(2, recent_poll, now_dt=now) == (False, 0)
    # 3 failures -> 2-day backoff -> skipped at 12h
    assert should_skip_circuit_breaker(3, recent_poll, now_dt=now) == (True, 2)
    # 4 failures -> 4-day backoff -> allowed after 5 days
    assert should_skip_circuit_breaker(4, old_poll, now_dt=now) == (False, 4)
    # 6 failures -> capped at 7 days -> skipped at 5 days
    assert should_skip_circuit_breaker(6, old_poll, now_dt=now) == (True, 7)
    # force=True always overrides
    assert should_skip_circuit_breaker(6, recent_poll, now_dt=now, force=True) == (False, 0)


def test_triage_closed_loop_auto_heals_resolved_jobs(tmp_path: Path) -> None:
    db = tmp_path / "heal.db"
    conn = sqlite3.connect(str(db))
    conn.executescript(
        """
        CREATE TABLE jurisdictions (
            ocd_division_id TEXT PRIMARY KEY, name TEXT, adapter_type TEXT, portal_url TEXT,
            status TEXT, health_status TEXT, consecutive_failures INTEGER DEFAULT 0, last_error TEXT DEFAULT ''
        );
        CREATE TABLE documents (
            doc_id INTEGER PRIMARY KEY, jurisdiction_id TEXT, meeting_date TEXT, doc_type TEXT,
            title TEXT, source_url TEXT, status TEXT, error_message TEXT
        );
        CREATE TABLE events (event_id TEXT PRIMARY KEY, jurisdiction_id TEXT);
        INSERT INTO jurisdictions VALUES
            ('ocd-division/country:us/state:co/place:sterling', 'Sterling', 'gov_web', 'https://s.gov', 'active', 'healthy', 0, '');
        INSERT INTO events VALUES ('ev1', 'ocd-division/country:us/state:co/place:sterling');
        """
    )
    conn.commit()
    conn.close()

    # Pre-seed an older open triage job for zero_events & adapter
    from civicpulse.agents.swarm import enqueue_swarm_job

    j1 = enqueue_swarm_job(
        db, job_type="agent_adapter", jurisdiction_id="ocd-division/country:us/state:co/place:sterling",
        target_ref="triage:zero_events:sterling",
    )
    j2 = enqueue_swarm_job(
        db, job_type="agent_adapter", jurisdiction_id="ocd-division/country:us/state:co/place:sterling",
        target_ref="triage:adapter:sterling",
    )

    rep = triage_failures(db, parity_path=None, out_summary_path=None, dry_run=False)
    assert rep["auto_healed_count"] == 2

    conn = sqlite3.connect(str(db))
    statuses = dict(conn.execute("SELECT job_id, status FROM agent_jobs WHERE job_id IN (?, ?)", (j1, j2)).fetchall())
    conn.close()
    assert statuses == {j1: "approved", j2: "approved"}


def test_health_monitor_detects_stale_and_quarantined_and_notifies(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    dir_file = data_dir / "directory.json"
    dir_file.write_text(json.dumps({"jurisdictions": [{"name": "Denver", "status": "active", "event_count": 50}]}), encoding="utf-8")
    parity_file = data_dir / "parity_report.json"
    parity_file.write_text(json.dumps({"dual_layer_summary": {"quarantined_count": 1, "open_gap_tickets": 2}}), encoding="utf-8")

    # Backdate directory.json mtime by 48 hours
    old_ts = time.time() - (48 * 3600)
    os.utime(dir_file, (old_ts, old_ts))

    rep = evaluate_health(db_path=tmp_path / "missing.db", data_dir=data_dir, max_stale_hours=36.0)
    assert rep["healthy"] is False
    assert any("stale_export" in i for i in rep["issues"])
    assert "quarantined_jurisdictions:1" in rep["issues"]

    with patch("civicpulse.pipeline.health_monitor.requests.post") as mock_post:
        notif = dispatch_notifications(
            rep,
            heartbeat_url="https://hc-ping.com/test-uuid",
            webhook_url="https://hooks.example.org/alert",
        )
    assert notif["heartbeat_sent"] is True
    assert notif["webhook_sent"] is True
    urls = [c.args[0] for c in mock_post.call_args_list]
    assert "https://hc-ping.com/test-uuid/fail" in urls
    assert "https://hooks.example.org/alert" in urls


def test_ops_admin_new_scalability_commands(tmp_path: Path) -> None:
    db = tmp_path / "c.db"
    cmd_direct, _ = ops_admin.build_task_command("run_daily", {"deploy_direct": True}, db_path=db)
    assert "-DeployDirect" in cmd_direct and "-Push" not in cmd_direct

    cmd_health, _ = ops_admin.build_task_command("health_check", {"notify": True}, db_path=db)
    assert "civicpulse.pipeline.health_monitor" in cmd_health and "--notify" in cmd_health

    cmd_css, _ = ops_admin.build_task_command("build_css", {"swap": True}, db_path=db)
    assert "--build" in cmd_css and "--swap" in cmd_css
