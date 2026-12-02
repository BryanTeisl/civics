from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from civicpulse.agents.job_queue import (
    QueueValuationInputs,
    enqueue_job,
    ingest_d1_intake_requests,
    run_orchestrator,
    score_job_priority,
)
from civicpulse.pipeline.build_us_map_shards import (
    build_state_shard,
    build_us_states_boot_layer,
    make_ocd_id,
)


def _fake_tiger_fetcher(url: str, where: str, out_fields: str, timeout: int = 30):
    poly = {
        "type": "Polygon",
        "coordinates": [[[-105.1, 40.5], [-105.0, 40.5], [-105.0, 40.6], [-105.1, 40.6], [-105.1, 40.5]]],
    }
    if "State_County/MapServer/0" in url:
        return [{"type": "Feature", "properties": {"STATE": "08", "NAME": "Colorado", "GEOID": "08"}, "geometry": poly}]
    if "Legislative/MapServer/0" in url:
        return [{"type": "Feature", "properties": {"GEOID": "0802", "NAME": "Congressional District 2", "BASENAME": "02"}, "geometry": poly}]
    return [{"type": "Feature", "properties": {"GEOID": "08069", "NAME": "Larimer County", "BASENAME": "Larimer"}, "geometry": poly}]


def test_state_sharded_map_etl_builds_boot_and_state_shards(tmp_path: Path):
    boot_path = build_us_states_boot_layer(tmp_path, fetcher=_fake_tiger_fetcher)
    boot_doc = json.loads(boot_path.read_text(encoding="utf-8"))
    assert len(boot_doc["features"]) == 1
    assert boot_doc["features"][0]["properties"]["shard_geo"] == "geo/states/co.geojson"

    info = build_state_shard("co", tmp_path, levels=("county", "federal"), fetcher=_fake_tiger_fetcher)
    assert info["features"] == 2
    assert (tmp_path / "geo" / "states" / "co.geojson").exists()
    idx_doc = json.loads((tmp_path / "data" / "states" / "co_index.json").read_text(encoding="utf-8"))
    ocd_ids = [j["ocd_division_id"] for j in idx_doc["jurisdictions"]]
    assert "ocd-division/country:us/state:co/county:larimer" in ocd_ids
    assert "ocd-division/country:us/state:co/cd:2" in ocd_ids
    assert make_ocd_id("wy", "federal", "At-Large", "00") == "ocd-division/country:us/state:wy/cd:at-large"


def test_queue_valuation_ranks_high_demand_recent_docs_above_stale_packets():
    hot_job = score_job_priority(
        QueueValuationInputs(
            open_intake_requests=2,
            subscriber_count=12,
            days_until_meeting=5,
            doc_category="upcoming_agenda",
            char_length=6000,
        )
    )
    stale_packet = score_job_priority(
        QueueValuationInputs(
            open_intake_requests=0,
            subscriber_count=0,
            days_since_meeting=200,
            doc_category="raw_packet",
            char_length=85_000,
            prior_attempts=1,
        )
    )
    assert hot_job > 80.0
    assert stale_packet < 25.0
    assert hot_job > stale_packet


def test_orchestrator_priority_order_eval_quarantine_and_dead_letter(tmp_path: Path):
    db_path = tmp_path / "jobs.db"
    enqueue_job(db_path, job_type="parse_minutes", jurisdiction_id="co:denver", target_ref="doc:low", priority_score=20.0)
    enqueue_job(db_path, job_type="parse_minutes", jurisdiction_id="co:foco", target_ref="doc:high", priority_score=92.0)
    enqueue_job(db_path, job_type="parse_minutes", jurisdiction_id="co:erie", target_ref="doc:bad_eval", priority_score=70.0)
    enqueue_job(db_path, job_type="parse_minutes", jurisdiction_id="co:broken", target_ref="doc:crash", priority_score=60.0, max_attempts=1)

    order_seen = []

    def fake_handler(job):
        order_seen.append(job["target_ref"])
        if job["target_ref"] == "doc:crash":
            raise ValueError("Malformed PDF")
        return True, {"target": job["target_ref"]}, "qwen2.5:1.5b"

    def fake_eval(job, result):
        if result["target"] == "doc:bad_eval":
            return False, "Tally mismatch in eval"
        return True, "ok"

    stats = run_orchestrator(db_path, handlers={"parse_minutes": fake_handler}, evaluator=fake_eval, max_jobs=10)
    assert order_seen == ["doc:high", "doc:bad_eval", "doc:crash", "doc:low"]
    assert stats["approved"] == 2
    assert stats["quarantined"] == 1
    assert stats["dead_letter"] == 1


def test_d1_intake_ingestion_enqueues_and_marks_queued(tmp_path: Path):
    db_path = tmp_path / "intake.db"
    patched = []

    class FakeResp:
        def __init__(self, payload):
            self._payload = payload
        def raise_for_status(self):
            return None
        def json(self):
            return self._payload

    def fake_get(url, headers=None, timeout=20):
        return FakeResp({
            "requests": [
                {"id": 42, "request_type": "jurisdiction_request", "jurisdiction_id": "ocd-division/country:us/state:wy/place:cheyenne", "component": "general"},
                {"id": 43, "request_type": "data_fix", "jurisdiction_id": "ocd-division/country:us/state:co/place:fort_collins", "component": "roster"},
            ]
        })

    def fake_patch(url, headers=None, json=None, timeout=15):
        patched.append(json)
        return FakeResp({"ok": True})

    n = ingest_d1_intake_requests(db_path, "https://example.pages.dev/api/intake", "secret", http_get=fake_get, http_patch=fake_patch)
    assert n == 2
    assert patched == [{"id": 42, "status": "queued"}, {"id": 43, "status": "queued"}]

    conn = sqlite3.connect(str(db_path))
    rows = conn.execute("SELECT job_type, target_ref, status FROM agent_jobs ORDER BY job_id").fetchall()
    conn.close()
    assert rows == [
        ("onboard_jurisdiction", "intake:42", "queued"),
        ("fix_roster", "intake:43", "queued"),
    ]
