from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path

from civicpulse.agents.swarm import (
    enqueue_onboarding_workflow,
    enqueue_swarm_job,
    ensure_swarm_schema,
    run_swarm_cycle,
)


def test_onboarding_dag_executes_in_order_and_forwards_handoffs(tmp_path: Path):
    db = tmp_path / "swarm.db"
    ensure_swarm_schema(db)

    wf = enqueue_onboarding_workflow(
        db,
        jurisdiction_id="ocd-division/country:us/state:co/place:loveland",
        jurisdiction_name="Loveland City Council",
        state="CO",
    )
    order: list[str] = []
    seen_adapter_url = []

    def scout_handler(job):
        order.append("scout")
        return True, {"landing_url": "https://loveland.civicweb.net/Portal/", "roster_url": "https://lovgov.org/council"}, "deterministic"

    def adapter_handler(job):
        order.append("adapter")
        payload = json.loads(job["payload_json"])
        seen_adapter_url.append(payload.get("landing_url"))
        return True, {"detected_adapter": "civicweb", "proposed_portal_url": payload.get("landing_url")}, "qwen2.5:3b"

    def roster_handler(job):
        order.append("roster")
        return True, {"members_found": 9}, "qwen2.5:3b"

    def spatial_handler(job):
        order.append("spatial")
        return True, {"feature_count": 4}, "qwen2.5:3b"

    def gate_handler(job):
        order.append("parity_gate")
        return True, {"passed": True}, "deterministic"

    stats = run_swarm_cycle(
        db,
        handlers={
            "agent_scout": scout_handler,
            "agent_adapter": adapter_handler,
            "agent_roster": roster_handler,
            "agent_spatial": spatial_handler,
            "agent_parity_gate": gate_handler,
        },
        max_jobs=10,
        io_workers=4,
        max_llm_concurrency=1,
        workflow_id=wf["workflow_id"],
    )

    assert stats["approved"] == 5
    assert stats["blocked"] == 0
    assert order[0] == "scout"
    assert order[1] == "adapter"
    assert set(order[2:4]) == {"roster", "spatial"}
    assert order[4] == "parity_gate"
    assert seen_adapter_url == ["https://loveland.civicweb.net/Portal/"]


def test_llm_concurrency_is_strictly_serialized_for_laptop_b(tmp_path: Path):
    db = tmp_path / "llm_cap.db"
    ensure_swarm_schema(db)

    for i in range(3):
        enqueue_swarm_job(
            db,
            job_type="agent_roster",
            jurisdiction_id=f"ocd-division/country:us/state:co/place:city_{i}",
            target_ref=f"gap:roster_{i}",
            requires_llm=True,
        )

    lock = threading.Lock()
    active_llm = 0
    peak_llm = 0

    def slow_llm_handler(job):
        nonlocal active_llm, peak_llm
        with lock:
            active_llm += 1
            peak_llm = max(peak_llm, active_llm)
        time.sleep(0.05)
        with lock:
            active_llm -= 1
        return True, {"ok": True}, "qwen2.5:3b-ctx4096"

    stats = run_swarm_cycle(
        db,
        handlers={"agent_roster": slow_llm_handler},
        max_jobs=5,
        io_workers=4,
        max_llm_concurrency=1,
    )

    assert stats["approved"] == 3
    assert peak_llm == 1


def test_failed_parent_blocks_downstream_and_handoff_cap_stops_loops(tmp_path: Path):
    db = tmp_path / "fail_block.db"
    ensure_swarm_schema(db)

    wf = enqueue_onboarding_workflow(
        db,
        jurisdiction_id="ocd-division/country:us/state:co/place:broken_town",
        jurisdiction_name="Broken Town",
    )
    capped_id = enqueue_swarm_job(
        db,
        job_type="agent_adapter",
        jurisdiction_id="ocd-division/country:us/state:co/place:loop_town",
        target_ref="gap:meeting_feed",
        handoff_depth=3,
    )

    def failing_scout(job):
        return False, {"error": "HTTP 403 WAF"}, "deterministic"

    stats = run_swarm_cycle(
        db,
        handlers={
            "agent_scout": failing_scout,
            "agent_adapter": lambda j: (True, {}, "qwen2.5:3b"),
            "agent_roster": lambda j: (True, {}, "qwen2.5:3b"),
            "agent_spatial": lambda j: (True, {}, "qwen2.5:3b"),
            "agent_parity_gate": lambda j: (True, {}, "deterministic"),
        },
        max_jobs=10,
        io_workers=2,
        max_llm_concurrency=1,
        max_handoff_depth=2,
    )

    assert stats["dead_letter"] >= 1
    assert stats["needs_review"] == 1
    assert stats["blocked"] >= 1

    conn = sqlite3.connect(str(db))
    statuses = dict(conn.execute("SELECT job_id, status FROM agent_jobs").fetchall())
    conn.close()

    assert statuses[wf["job_ids"]["scout"]] == "dead_letter"
    assert statuses[wf["job_ids"]["adapter"]] == "blocked"
    assert statuses[capped_id] == "needs_review"


def test_scout_resolved_url_supersedes_seed_landing_url(tmp_path: Path):
    db = tmp_path / "handoff_override.db"
    ensure_swarm_schema(db)

    wf = enqueue_onboarding_workflow(
        db,
        jurisdiction_id="ocd-division/country:us/state:co/place:firestone",
        jurisdiction_name="Firestone Board of Trustees",
        landing_url="https://www.firestoneco.gov/AgendaCenter",
    )
    adapter_seen = {}

    def scout_fn(job):
        return True, {
            "landing_url": "https://www.firestoneco.gov/Agendas",
            "portal_url": "https://www.firestoneco.gov/Agendas",
        }, "deterministic"

    def adapter_fn(job):
        p = json.loads(job["payload_json"])
        adapter_seen["landing_url"] = p.get("landing_url")
        adapter_seen["seed_landing_url"] = p.get("seed_landing_url")
        return True, {"detected_adapter": "civicplus", "proposed_portal_url": p.get("landing_url")}, "deterministic"

    stats = run_swarm_cycle(
        db,
        handlers={
            "agent_scout": scout_fn,
            "agent_adapter": adapter_fn,
            "agent_roster": lambda j: (True, {"extracted_count": 5}, "qwen2.5:3b"),
            "agent_spatial": lambda j: (True, {"feature_count": 4}, "qwen2.5:3b"),
            "agent_parity_gate": lambda j: (True, {"passed": True}, "deterministic"),
        },
        max_jobs=10,
        io_workers=2,
        max_llm_concurrency=1,
        workflow_id=wf["workflow_id"],
    )

    assert stats["approved"] == 5
    assert adapter_seen["landing_url"] == "https://www.firestoneco.gov/Agendas"
    assert adapter_seen["seed_landing_url"] == "https://www.firestoneco.gov/AgendaCenter"


def test_reenqueue_same_jurisdiction_onboarding_does_not_collide(tmp_path: Path):
    db = tmp_path / "reenqueue.db"
    ensure_swarm_schema(db)

    wf1 = enqueue_onboarding_workflow(
        db,
        jurisdiction_id="ocd-division/country:us/state:co/place:firestone",
        jurisdiction_name="Firestone Board of Trustees",
    )
    wf2 = enqueue_onboarding_workflow(
        db,
        jurisdiction_id="ocd-division/country:us/state:co/place:firestone",
        jurisdiction_name="Firestone Board of Trustees",
    )
    assert wf1["workflow_id"] != wf2["workflow_id"]
    assert wf1["job_ids"]["scout"] != wf2["job_ids"]["scout"]
