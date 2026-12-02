from __future__ import annotations

import json
import sqlite3
from datetime import date
from pathlib import Path

from civicpulse.agents.cli_dispatch import hydrate_job_payload
from civicpulse.pipeline.digest_pacing import filter_subscribers_for_daily_send
from civicpulse.pipeline.dual_checklist import apply_quarantine_gate


def test_cli_dispatch_hydrates_adapter_spatial_and_votes_payloads(tmp_path: Path):
    db_path = tmp_path / "hydrate.db"
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE jurisdictions (ocd_division_id TEXT PRIMARY KEY, name TEXT, portal_url TEXT, adapter_type TEXT);
        CREATE TABLE entities (ocd_person_id TEXT PRIMARY KEY, jurisdiction_id TEXT, name TEXT, district TEXT, active INTEGER);
        CREATE TABLE documents (doc_id INTEGER PRIMARY KEY, jurisdiction_id TEXT, doc_type TEXT, status TEXT, meeting_date TEXT, title TEXT, raw_text TEXT);
        INSERT INTO jurisdictions VALUES ('ocd-division/country:us/state:co/place:aurora', 'Aurora City Council', 'https://www.auroragov.org/meetings', 'gov_web');
        INSERT INTO entities VALUES ('p1', 'ocd-division/country:us/state:co/place:aurora', 'Alice A', 'Ward 1', 1);
        INSERT INTO entities VALUES ('p2', 'ocd-division/country:us/state:co/place:aurora', 'Bob B', 'At-Large', 1);
        INSERT INTO documents VALUES (7, 'ocd-division/country:us/state:co/place:aurora', 'minutes', 'pending', '2026-11-25', 'Council Minutes', '""" + ("Substantive council action text. " * 10) + """');
        """
    )
    conn.commit()
    conn.close()

    jid = "ocd-division/country:us/state:co/place:aurora"
    j_adapt = hydrate_job_payload(db_path, {"job_type": "agent_adapter", "jurisdiction_id": jid, "payload_json": "{}"})
    assert json.loads(j_adapt["payload_json"])["landing_url"] == "https://www.auroragov.org/meetings"

    j_spat = hydrate_job_payload(db_path, {"job_type": "agent_spatial", "jurisdiction_id": jid, "payload_json": "{}"})
    assert json.loads(j_spat["payload_json"])["sqlite_districts"] == ["Ward 1"]

    j_votes = hydrate_job_payload(db_path, {"job_type": "agent_votes", "jurisdiction_id": jid, "payload_json": "{}"})
    vp = json.loads(j_votes["payload_json"])
    assert len(vp["active_entities"]) == 2
    assert vp["doc_id"] == 7
    assert len(vp["raw_text"]) >= 200


def test_quarantine_gate_promotes_global_files_and_passing_shards_only(tmp_path: Path):
    staging = tmp_path / "staging"
    live = tmp_path / "live"
    staging.mkdir()
    live.mkdir()
    (staging / "directory.json").write_text('{"v": 2}', encoding="utf-8")
    (staging / "good.json").write_text('{"ok": true}', encoding="utf-8")
    (staging / "bad.json").write_text('{"corrupt": true}', encoding="utf-8")
    (live / "bad.json").write_text('{"last_good": true}', encoding="utf-8")

    dual_report = {
        "dual_layer": {
            "jur:good": {"shard_file": "good.json", "internal_gate": {"passed": True}},
            "jur:bad": {"shard_file": "bad.json", "internal_gate": {"passed": False}},
        }
    }
    res = apply_quarantine_gate(staging, live, dual_report)
    assert res["promoted"] == ["jur:good"]
    assert res["quarantined"] == ["jur:bad"]
    assert json.loads((live / "directory.json").read_text(encoding="utf-8")) == {"v": 2}
    assert json.loads((live / "good.json").read_text(encoding="utf-8")) == {"ok": True}
    assert json.loads((live / "bad.json").read_text(encoding="utf-8")) == {"last_good": True}


def test_resend_daily_pacing_caps_and_weekday_buckets():
    subs = [{"id": i, "email": f"u{i}@example.com", "active": 1} for i in range(1, 250)]
    capped = filter_subscribers_for_daily_send(subs, daily_cap=95, weekday_bucket=False)
    assert len(capped) == 95

    monday = date(2026, 11, 30)  # weekday() == 0
    bucketed = filter_subscribers_for_daily_send(subs, daily_cap=95, weekday_bucket=True, today=monday)
    assert all(s["id"] % 7 == 0 for s in bucketed)
    assert 30 <= len(bucketed) <= 40
