from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from civicpulse.pipeline.dual_checklist import (
    _jur_filename,
    apply_quarantine_gate,
    build_dual_layer_report,
)


def _seed_mini_env(tmp_path: Path, *, bad_roster: bool = False):
    db_path = tmp_path / "test.db"
    public_dir = tmp_path / "public"
    (public_dir / "data").mkdir(parents=True)
    (public_dir / "geo").mkdir(parents=True)
    (public_dir / "embed.html").write_text("<html></html>", encoding="utf-8")

    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE jurisdictions (
            ocd_division_id TEXT PRIMARY KEY,
            name TEXT,
            level TEXT,
            status TEXT,
            adapter_type TEXT,
            portal_url TEXT,
            last_polled_at TEXT
        );
        CREATE TABLE entities (
            ocd_person_id TEXT PRIMARY KEY,
            jurisdiction_id TEXT,
            name TEXT,
            role TEXT,
            district TEXT,
            active INTEGER DEFAULT 1,
            photo_url TEXT,
            portal_url TEXT,
            bio_extra_json TEXT
        );
        CREATE TABLE documents (
            doc_id INTEGER PRIMARY KEY AUTOINCREMENT,
            jurisdiction_id TEXT,
            doc_type TEXT,
            status TEXT,
            meeting_date TEXT,
            source_url TEXT
        );
        CREATE TABLE events (
            event_id TEXT PRIMARY KEY,
            jurisdiction_id TEXT,
            meeting_date TEXT,
            title TEXT,
            source_url TEXT
        );
        CREATE TABLE entity_actions (
            action_id INTEGER PRIMARY KEY AUTOINCREMENT,
            event_id TEXT,
            entity_id TEXT,
            action_type TEXT,
            value TEXT
        );
        """
    )

    jid = "ocd-division/country:us/state:co/place:fort_collins"
    conn.execute(
        "INSERT INTO jurisdictions VALUES (?, 'Fort Collins City Council', 'city', 'active', 'civicclerk', 'https://fortcollinsco.portal.civicclerk.com/', '2026-12-01T12:00:00Z')",
        (jid,),
    )
    roster = (
        [("p1", "Jane Doe", "District 1"), ("p2", "John Smith", "District 2"), ("p3", "Sarah White", "District 3")]
        if bad_roster
        else [("p1", "Emily Francis", "At-Large"), ("p2", "Susan Gutowsky", "District 1"), ("p3", "Josh Fudge", "District 2")]
    )
    for pid, name, dist in roster:
        conn.execute(
            "INSERT INTO entities VALUES (?, ?, ?, 'Councilmember', ?, 1, '', '', '{}')",
            (pid, jid, name, dist),
        )
    conn.execute(
        "INSERT INTO documents (jurisdiction_id, doc_type, status, meeting_date, source_url) VALUES (?, 'minutes', 'processed', '2026-11-20', 'https://fortcollinsco.portal.civicclerk.com/event/1')",
        (jid,),
    )
    conn.execute(
        "INSERT INTO events VALUES ('ev1', ?, '2026-11-20', 'Ord 10', 'https://fortcollinsco.portal.civicclerk.com/event/1')",
        (jid,),
    )
    conn.execute("INSERT INTO entity_actions (event_id, entity_id, action_type, value) VALUES ('ev1', 'p1', 'vote', 'Yes')")
    conn.commit()
    conn.close()

    geojson = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "properties": {"parent_ocd_id": jid, "district": "District 1"},
                "geometry": {"type": "Polygon", "coordinates": [[[-105.1, 40.5], [-105.0, 40.5], [-105.0, 40.6], [-105.1, 40.5]]]},
            },
            {
                "type": "Feature",
                "properties": {"parent_ocd_id": jid, "district": "District 2"},
                "geometry": {"type": "Polygon", "coordinates": [[[-105.2, 40.5], [-105.1, 40.5], [-105.1, 40.6], [-105.2, 40.5]]]},
            },
        ],
    }
    (public_dir / "geo" / "boundaries.geojson").write_text(json.dumps(geojson), encoding="utf-8")
    (public_dir / "data" / _jur_filename(jid)).write_text(json.dumps({"jurisdiction_id": jid}), encoding="utf-8")
    return db_path, public_dir, jid


def test_dual_layer_report_passes_clean_jurisdiction_with_intake_payload(tmp_path: Path):
    db_path, public_dir, jid = _seed_mini_env(tmp_path, bad_roster=False)
    queue_path = tmp_path / "logs" / "agent_queue.json"

    rep = build_dual_layer_report(db_path, public_dir, queue_path=queue_path)
    assert rep["dual_layer_summary"]["internal_gate_passed"] == 1
    assert rep["dual_layer_summary"]["quarantined_count"] == 0

    cov = rep["dual_layer"][jid]["public_coverage"]
    assert cov["roster_badge"] == "Verified Official Roster"
    assert cov["district_badge"] == "Exact District Lookup"
    assert cov["votes_badge"] == "Auditable Roll Calls"
    assert cov["intake_payload"]["requestType"] == "data_fix"
    assert cov["intake_payload"]["jurisdictionId"] == jid


def test_quarantine_gate_enqueues_agent_job_and_preserves_good_shard(tmp_path: Path):
    db_path, public_dir, jid = _seed_mini_env(tmp_path, bad_roster=True)
    queue_path = tmp_path / "logs" / "agent_queue.json"
    rep = build_dual_layer_report(db_path, public_dir, queue_path=queue_path)

    assert rep["dual_layer_summary"]["quarantined_count"] == 1
    assert "elected_roster" in rep["dual_layer"][jid]["internal_gate"]["critical_failed"]

    # Confirm gap was auto-enqueued in SQLite agent_jobs table
    conn = sqlite3.connect(str(db_path))
    jobs = conn.execute("SELECT job_type, target_ref, status FROM agent_jobs").fetchall()
    conn.close()
    assert ("agent_roster", "gap:elected_roster", "queued") in jobs

    # Confirm quarantine gate preserves existing live shard
    staging_dir = tmp_path / "staging"
    live_dir = tmp_path / "live"
    staging_dir.mkdir()
    live_dir.mkdir()
    fname = _jur_filename(jid)
    (live_dir / fname).write_text('{"status": "last_known_good"}', encoding="utf-8")
    (staging_dir / fname).write_text('{"status": "corrupted_new"}', encoding="utf-8")

    res = apply_quarantine_gate(staging_dir, live_dir, rep)
    assert res["quarantined"] == [jid]
    assert json.loads((live_dir / fname).read_text(encoding="utf-8"))["status"] == "last_known_good"


def test_safe_copy_file_retries_transient_winerror_1224(tmp_path: Path, monkeypatch):
    import os
    from civicpulse.pipeline.dual_checklist import _safe_copy_file

    src = tmp_path / "staged.json"
    dst = tmp_path / "live.json"
    src.write_text('{"ok": true}', encoding="utf-8")
    dst.write_text('{"ok": false}', encoding="utf-8")

    real_replace = os.replace
    calls = {"n": 0}

    def flaky_replace(a, b):
        calls["n"] += 1
        if calls["n"] < 3:
            err = OSError("user-mapped section open")
            err.winerror = 1224
            raise err
        return real_replace(a, b)

    monkeypatch.setattr(os, "replace", flaky_replace)
    _safe_copy_file(src, dst, attempts=5)
    assert calls["n"] == 3
    assert json.loads(dst.read_text(encoding="utf-8")) == {"ok": True}
