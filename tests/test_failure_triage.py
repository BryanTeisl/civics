from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from civicpulse.pipeline.failure_triage import triage_failures


def _setup_triage_fixture(tmp_path: Path) -> tuple[Path, Path]:
    db = tmp_path / "triage.db"
    conn = sqlite3.connect(str(db))
    conn.executescript(
        """
        CREATE TABLE jurisdictions (
            ocd_division_id TEXT PRIMARY KEY,
            name TEXT,
            adapter_type TEXT,
            portal_url TEXT,
            status TEXT,
            health_status TEXT,
            consecutive_failures INTEGER DEFAULT 0,
            last_error TEXT DEFAULT ''
        );
        CREATE TABLE documents (
            doc_id INTEGER PRIMARY KEY AUTOINCREMENT,
            jurisdiction_id TEXT,
            meeting_date TEXT,
            doc_type TEXT,
            title TEXT,
            source_url TEXT,
            status TEXT,
            error_message TEXT
        );
        CREATE TABLE events (
            event_id TEXT PRIMARY KEY,
            jurisdiction_id TEXT
        );

        INSERT INTO jurisdictions VALUES
            ('ocd-division/country:us/state:co/place:broken_city', 'Broken City', 'legistar', 'https://broken.legistar.com', 'active', 'error', 2, 'HTTP 403'),
            ('ocd-division/country:us/state:co/place:empty_city', 'Empty City', 'civicclerk', 'https://empty.portal.civicclerk.com', 'active', 'healthy', 0, ''),
            ('ocd-division/country:us/state:co/place:healthy_city', 'Healthy City', 'civicclerk', 'https://healthy.portal.civicclerk.com', 'active', 'healthy', 0, '');

        INSERT INTO documents (jurisdiction_id, meeting_date, doc_type, title, source_url, status, error_message) VALUES
            ('ocd-division/country:us/state:co/place:healthy_city', '2026-12-10', 'minutes', 'Minutes Dec 10', 'https://example.org/m1.pdf', 'dead_letter', 'JSON decode error');

        INSERT INTO events VALUES
            ('ev1', 'ocd-division/country:us/state:co/place:healthy_city'),
            ('ev2', 'ocd-division/country:us/state:co/place:broken_city');
        """
    )
    conn.commit()
    conn.close()

    parity = tmp_path / "parity.json"
    parity.write_text(
        json.dumps(
            {
                "dual_layer": {
                    "ocd-division/country:us/state:co/place:healthy_city": {
                        "name": "Healthy City",
                        "internal_gate": {
                            "passed": False,
                            "components": {
                                "spatial_boundaries": {
                                    "status": "fail",
                                    "severity": "critical",
                                    "recommended_agent": "spatial",
                                    "detail": "Missing ward map",
                                }
                            },
                        },
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    return db, parity


def test_triage_enqueues_typed_jobs_and_deduplicates(tmp_path: Path) -> None:
    db, parity = _setup_triage_fixture(tmp_path)
    out_report = tmp_path / "triage_report.json"

    # Dry-run finds all 4 categories without mutating DB or writing report
    dry = triage_failures(db, parity_path=parity, out_summary_path=out_report, dry_run=True)
    assert dry["candidates_found"] == 4
    assert dry["enqueued_count"] == 4
    assert not out_report.exists()

    # Live run enqueues 4 deduplicated jobs and writes summary
    first = triage_failures(db, parity_path=parity, out_summary_path=out_report, dry_run=False)
    assert first["enqueued_count"] == 4
    assert first["skipped_existing_count"] == 0
    assert out_report.exists()

    types = {(e["job_type"], e["target_ref"]) for e in first["enqueued"]}
    assert ("agent_adapter", "triage:adapter:broken_city") in types
    assert ("agent_adapter", "triage:zero_events:empty_city") in types
    assert ("agent_votes", "triage:votes:doc:1") in types
    assert ("agent_spatial", "triage:parity:healthy_city:spatial_boundaries") in types

    # Second run is completely idempotent (0 duplicates added)
    second = triage_failures(db, parity_path=parity, out_summary_path=out_report, dry_run=False)
    assert second["enqueued_count"] == 0
    assert second["skipped_existing_count"] == 4

    # Even after jobs move to terminal statuses (dead_letter / approved), re-running never raises IntegrityError
    conn = sqlite3.connect(str(db))
    conn.execute("UPDATE agent_jobs SET status = 'dead_letter' WHERE job_type = 'agent_votes'")
    conn.execute("UPDATE agent_jobs SET status = 'approved' WHERE job_type = 'agent_spatial'")
    conn.commit()
    conn.close()

    third = triage_failures(db, parity_path=parity, out_summary_path=out_report, dry_run=False)
    assert third["enqueued_count"] == 0
    assert third["skipped_existing_count"] == 4
