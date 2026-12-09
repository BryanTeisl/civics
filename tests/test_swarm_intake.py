from __future__ import annotations

import sqlite3
from pathlib import Path

from civicpulse.agents.swarm_handlers import sync_intake_to_swarm


def test_sync_intake_groups_requests_boosts_priority_and_spawns_dag_and_repairs(tmp_path: Path):
    db = tmp_path / "intake.db"
    acked: list[int] = []

    sample_requests = [
        # 3 residents request Golden -> 1 onboarding DAG with demand boost (+10)
        {"id": 101, "request_type": "jurisdiction_request", "jurisdiction_id": "ocd-division/country:us/state:co/place:golden", "jurisdiction_name": "Golden City Council"},
        {"id": 102, "request_type": "jurisdiction_request", "jurisdiction_id": "ocd-division/country:us/state:co/place:golden", "jurisdiction_name": "Golden City Council"},
        {"id": 103, "request_type": "jurisdiction_request", "jurisdiction_id": "ocd-division/country:us/state:co/place:golden", "jurisdiction_name": "Golden City Council"},
        # 1 resident reports a spatial bug in Greeley -> 1 targeted agent_spatial repair job
        {"id": 104, "request_type": "data_fix", "jurisdiction_id": "ocd-division/country:us/state:co/place:greeley", "component": "spatial", "details": "Ward 2 polygon missing"},
    ]

    res = sync_intake_to_swarm(
        db,
        requests_override=sample_requests,
        ack_fn=lambda ids: acked.extend(ids),
    )

    assert res["workflows_enqueued"] == 1
    assert res["repair_jobs_enqueued"] == 1
    assert set(acked) == {101, 102, 103, 104}

    conn = sqlite3.connect(str(db))
    scout_priority = conn.execute(
        "SELECT priority_score FROM agent_jobs WHERE job_type = 'agent_scout' AND jurisdiction_id LIKE '%:golden'"
    ).fetchone()[0]
    repair_job = conn.execute(
        "SELECT job_type, target_ref FROM agent_jobs WHERE jurisdiction_id LIKE '%:greeley'"
    ).fetchone()
    conn.close()

    assert scout_priority == 80.0  # 70 base + 10 for 2 extra requests
    assert repair_job == ("agent_spatial", "intake:fix:104:spatial")

    # Second run while Golden workflow is still queued must skip duplicates
    res2 = sync_intake_to_swarm(db, requests_override=sample_requests[:1])
    assert res2["workflows_enqueued"] == 0
    assert res2["skipped"] == 1
