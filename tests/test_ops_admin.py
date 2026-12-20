from __future__ import annotations

import json
import sqlite3
import sys
import threading
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import ops_admin  # noqa: E402
import ops_dashboard  # noqa: E402


def _make_temp_db(tmp_path: Path) -> Path:
    db = tmp_path / "test_civic.db"
    conn = sqlite3.connect(str(db))
    conn.executescript(
        """
        CREATE TABLE jurisdictions (
            ocd_division_id TEXT PRIMARY KEY,
            name TEXT,
            level TEXT,
            adapter_type TEXT,
            health_status TEXT,
            last_polled_at TEXT,
            last_error TEXT,
            portal_url TEXT,
            status TEXT
        );
        CREATE TABLE documents (
            doc_id INTEGER PRIMARY KEY AUTOINCREMENT,
            jurisdiction_id TEXT,
            meeting_date TEXT,
            doc_type TEXT,
            title TEXT,
            source_url TEXT,
            raw_text TEXT,
            status TEXT,
            retry_count INTEGER DEFAULT 0,
            error_message TEXT,
            created_at TEXT,
            processed_at TEXT
        );
        CREATE TABLE events (
            event_id TEXT PRIMARY KEY,
            jurisdiction_id TEXT,
            qa_status TEXT
        );
        CREATE TABLE entities (
            ocd_person_id TEXT PRIMARY KEY,
            jurisdiction_id TEXT,
            active INTEGER DEFAULT 1
        );
        CREATE TABLE agent_jobs (
            job_id INTEGER PRIMARY KEY AUTOINCREMENT,
            job_type TEXT,
            jurisdiction_id TEXT,
            target_ref TEXT,
            priority_score REAL,
            status TEXT,
            attempts INTEGER DEFAULT 0,
            max_attempts INTEGER DEFAULT 2,
            model_used TEXT,
            elapsed_ms INTEGER,
            error_log TEXT,
            workflow_id TEXT,
            depends_on_job_id INTEGER,
            requires_llm INTEGER DEFAULT 0,
            created_at TEXT,
            updated_at TEXT
        );
        INSERT INTO jurisdictions VALUES
            ('ocd-division/country:us/state:co/place:testville', 'Testville City Council', 'city', 'civicclerk', 'healthy', '2026-12-19', '', 'https://example.org', 'active');
        INSERT INTO documents (jurisdiction_id, meeting_date, doc_type, title, source_url, status, retry_count, error_message) VALUES
            ('ocd-division/country:us/state:co/place:testville', '2026-12-10', 'minutes', 'Council Minutes Dec 10', 'https://example.org/m1', 'dead_letter', 3, 'timeout'),
            ('ocd-division/country:us/state:co/place:testville', '2026-12-15', 'agenda', 'Council Agenda Dec 15', 'https://example.org/a1', 'pending', 0, NULL),
            ('ocd-division/country:us/state:co/place:testville', '2026-12-01', '2104-2333', 'Weird Type Row', 'https://example.org/w1', 'skipped', 0, NULL);
        INSERT INTO events VALUES ('ev1', 'ocd-division/country:us/state:co/place:testville', 'verified');
        INSERT INTO entities VALUES ('p1', 'ocd-division/country:us/state:co/place:testville', 1);
        INSERT INTO agent_jobs (job_type, jurisdiction_id, target_ref, status, attempts, max_attempts, error_log, workflow_id, updated_at) VALUES
            ('agent_votes', 'ocd-division/country:us/state:co/place:testville', 'doc:1', 'dead_letter', 2, 2, 'bad json', 'wf:1', '2026-12-19T00:00:00Z'),
            ('agent_roster', 'ocd-division/country:us/state:co/place:testville', 'jur:1', 'approved', 1, 2, '', 'wf:1', '2026-12-19T00:01:00Z');
        """
    )
    conn.commit()
    conn.close()
    return db


def test_ingestion_overview_and_doc_actions(tmp_path: Path) -> None:
    db = _make_temp_db(tmp_path)
    ov = ops_admin.get_ingestion_overview(db)
    assert ov["present"] is True
    assert ov["malformed_count"] == 1
    assert len(ov["jurisdictions"]) == 1
    assert ov["jurisdictions"][0]["minutes_dead_letter"] == 1

    malformed = ops_admin.query_documents(db, doc_type="malformed")
    assert malformed["total"] == 1
    bad_id = malformed["rows"][0]["doc_id"]

    res = ops_admin.update_documents(db, [bad_id], "set_doc_type", new_doc_type="agenda")
    assert res["ok"] and res["affected"] == 1
    assert ops_admin.get_ingestion_overview(db)["malformed_count"] == 0

    requeued = ops_admin.bulk_requeue_documents(db, status="dead_letter", doc_type="minutes")
    assert requeued["ok"] and requeued["affected"] == 1
    pending = ops_admin.query_documents(db, status="pending", doc_type="minutes")
    assert pending["total"] == 1


def test_agent_jobs_query_and_actions(tmp_path: Path) -> None:
    db = _make_temp_db(tmp_path)
    dl = ops_admin.query_agent_jobs(db, status="dead_letter")
    assert dl["total"] == 1
    jid = dl["rows"][0]["job_id"]

    res = ops_admin.update_agent_jobs(db, [jid], "requeue")
    assert res["ok"] and res["affected"] == 1

    queued = ops_admin.query_agent_jobs(db, status="queued")
    assert queued["total"] == 1
    assert queued["rows"][0]["attempts"] == 0


def test_build_task_command_allowlist(tmp_path: Path) -> None:
    db = tmp_path / "c.db"
    argv, label = ops_admin.build_task_command(
        "swarm_onboard",
        {"name": "Loveland City Council", "state": "CO", "level": "city", "dry_run": True},
        db_path=db,
    )
    assert "swarm" in argv and "--onboard" in argv and "--dry-run" in argv
    assert "Loveland City Council" in label

    with pytest.raises(ValueError):
        ops_admin.build_task_command("rm_rf_everything", {}, db_path=db)

    with pytest.raises(ValueError):
        ops_admin.build_task_command("swarm_onboard", {"name": ""}, db_path=db)

    for tid in ("triage_failures", "vote_repair_judge", "ocr_empty_pdfs", "agenda_briefings", "eval_contract", "eval_faithfulness", "eval_sample_golden"):
        cmd, lbl = ops_admin.build_task_command(tid, {"dry_run": True}, db_path=db)
        assert cmd and lbl


def test_ops_dashboard_http_endpoints(tmp_path: Path) -> None:
    db = _make_temp_db(tmp_path)
    parity = tmp_path / "parity.json"
    parity.write_text(json.dumps({"dual_layer": {}}), encoding="utf-8")
    proposals = tmp_path / "proposals"
    proposals.mkdir()

    server = ThreadingHTTPServer(("127.0.0.1", 0), ops_dashboard.make_handler(db, parity, proposals))
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        base = f"http://127.0.0.1:{port}"
        with urllib.request.urlopen(base + "/", timeout=5) as r:
            html = r.read().decode("utf-8")
            assert "Ingestion Admin" in html
            assert "Daily Admin" in html
            assert "Swarm Management Controls" in html

        with urllib.request.urlopen(base + "/api/ingestion/overview", timeout=5) as r:
            ov = json.loads(r.read().decode("utf-8"))
            assert ov["malformed_count"] == 1

        with urllib.request.urlopen(base + "/api/jobs?status=dead_letter", timeout=5) as r:
            jobs = json.loads(r.read().decode("utf-8"))
            assert jobs["total"] == 1

        req = urllib.request.Request(
            base + "/api/ingestion/bulk_requeue",
            data=json.dumps({"status": "dead_letter", "doc_type": "minutes"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5) as r:
            res = json.loads(r.read().decode("utf-8"))
            assert res["ok"] and res["affected"] == 1
    finally:
        server.shutdown()
        server.server_close()
