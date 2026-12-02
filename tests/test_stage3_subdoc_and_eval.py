from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from civicpulse.agents.evaluator import evaluate_vote_extraction
from civicpulse.agents.job_queue import enqueue_job, run_orchestrator
from civicpulse.agents.local_runner import RunnerConfig
from civicpulse.agents.vote_agent import make_vote_job_handler, run_vote_agent, segment_meeting_text


SAMPLE_MINUTES = """
Call to Order
Mayor Emily Francis called the meeting to order at 6:00 PM.

Pledge of Allegiance
Council recited the Pledge of Allegiance.

Item 1. Ordinance No. 2026-14: Stormwater Utility Fee Update
Council considered Ordinance No. 2026-14 updating monthly stormwater utility fees by 4%.
Roll call vote: Emily Francis - Yes, Susan Gutowsky - Yes, Josh Fudge - No.
Motion carried 2-1.

Item 2. Resolution No. 2026-08: Transit Corridor Grant Application
Council considered Resolution No. 2026-08 authorizing a $1.5M state transit grant application.
Roll call vote: Emily Francis - Yes, Susan Gutowsky - Yes, Josh Fudge - Yes.
Resolution adopted 3-0.

Adjournment
Meeting adjourned at 8:15 PM.
""".strip()

SAMPLE_ROSTER = [
    {"ocd_person_id": "ocd-person/fc_1", "name": "Emily Francis", "active": 1},
    {"ocd_person_id": "ocd-person/fc_2", "name": "Susan Gutowsky", "active": 1},
    {"ocd_person_id": "ocd-person/fc_3", "name": "Josh Fudge", "active": 1},
]


def test_segmenter_drops_housekeeping_and_isolates_agenda_items():
    segments = segment_meeting_text(SAMPLE_MINUTES)
    assert len(segments) == 2
    assert "Ordinance No. 2026-14" in segments[0]
    assert "Resolution No. 2026-08" in segments[1]
    assert not any("Pledge of Allegiance" in s for s in segments)


def test_scanned_pdf_routes_to_dead_letter_without_calling_llm():
    called = False

    def should_not_run(prompt, cfg):
        nonlocal called
        called = True
        return "{}"

    res = run_vote_agent(
        raw_text="Page 1",
        doc_title="Scanned Minutes",
        active_entities=SAMPLE_ROSTER,
        config=RunnerConfig.from_env("laptop"),
        llm_fn=should_not_run,
    )
    assert res.status == "dead_letter"
    assert called is False


def test_orchestrator_approves_grounded_subdoc_extraction(tmp_path: Path):
    db_path = tmp_path / "stage3.db"
    enqueue_job(
        db_path,
        job_type="agent_votes",
        jurisdiction_id="ocd-division/country:us/state:co/place:fort_collins",
        target_ref="doc:999",
        priority_score=85.0,
        payload={
            "title": "Regular Council Minutes",
            "raw_text": SAMPLE_MINUTES,
            "active_entities": SAMPLE_ROSTER,
        },
    )

    def fake_llm(prompt: str, cfg: RunnerConfig) -> str:
        if "Ordinance No. 2026-14" in prompt:
            return json.dumps({
                "events": [{
                    "title": "Ordinance No. 2026-14: Stormwater Utility Fee Update",
                    "event_type": "ordinance",
                    "topic": "Utilities",
                    "outcome": "Passed",
                    "yes_count": 2,
                    "no_count": 1,
                    "abstain_count": 0,
                    "absent_count": 0,
                    "plain_summary": "Updates monthly stormwater utility fees by 4%.",
                    "evidence_quote": "Motion carried 2-1.",
                    "votes": [
                        {"name": "Emily Francis", "vote": "Yes", "rationale_summary": "", "verbatim_quote": ""},
                        {"name": "Susan Gutowsky", "vote": "Yes", "rationale_summary": "", "verbatim_quote": ""},
                        {"name": "Josh Fudge", "vote": "No", "rationale_summary": "", "verbatim_quote": ""},
                        {"name": "Hallucinated Ghost", "vote": "Yes", "rationale_summary": "", "verbatim_quote": ""},
                    ],
                }]
            })
        return json.dumps({
            "events": [{
                "title": "Resolution No. 2026-08: Transit Corridor Grant Application",
                "event_type": "resolution",
                "topic": "Transit",
                "outcome": "Passed",
                "yes_count": 3,
                "no_count": 0,
                "abstain_count": 0,
                "absent_count": 0,
                "plain_summary": "Authorizes a $1.5M state transit grant application.",
                "evidence_quote": "Resolution adopted 3-0.",
                "votes": [
                    {"name": "Emily Francis", "vote": "Yes", "rationale_summary": "", "verbatim_quote": ""},
                    {"name": "Susan Gutowsky", "vote": "Yes", "rationale_summary": "", "verbatim_quote": ""},
                    {"name": "Josh Fudge", "vote": "Yes", "rationale_summary": "", "verbatim_quote": ""},
                ],
            }]
        })

    handler = make_vote_job_handler(config=RunnerConfig.from_env("laptop"), llm_fn=fake_llm)
    stats = run_orchestrator(
        db_path,
        handlers={"agent_votes": handler},
        evaluator=evaluate_vote_extraction,
        max_jobs=5,
    )
    assert stats["approved"] == 1
    assert stats["quarantined"] == 0

    conn = sqlite3.connect(str(db_path))
    status, res_json = conn.execute("SELECT status, result_json FROM agent_jobs").fetchone()
    conn.close()
    assert status == "approved"
    parsed = json.loads(res_json)
    assert len(parsed["events"]) == 2
    # Hallucinated Ghost was stripped by FK validator before evaluation
    assert len(parsed["rejected_votes"]) == 1
    assert parsed["rejected_votes"][0]["name"] == "Hallucinated Ghost"


def test_evaluator_quarantines_ungrounded_quote_and_tally_contradiction(tmp_path: Path):
    db_path = tmp_path / "stage3_bad.db"
    enqueue_job(
        db_path,
        job_type="agent_votes",
        jurisdiction_id="ocd-division/country:us/state:co/place:fort_collins",
        target_ref="doc:bad_eval",
        priority_score=80.0,
        payload={
            "title": "Regular Council Minutes",
            "raw_text": SAMPLE_MINUTES,
            "active_entities": SAMPLE_ROSTER,
        },
    )

    def hallucinating_llm(prompt: str, cfg: RunnerConfig) -> str:
        return json.dumps({
            "events": [{
                "title": "Ordinance No. 2026-14",
                "event_type": "ordinance",
                "topic": "Utilities",
                "outcome": "Passed",
                "yes_count": 1,
                "no_count": 2,  # Contradicts Passed
                "abstain_count": 0,
                "absent_count": 0,
                "plain_summary": "Fake summary.",
                "evidence_quote": "This sentence does not exist anywhere in the PDF.",
                "votes": [],
            }]
        })

    handler = make_vote_job_handler(config=RunnerConfig.from_env("laptop"), llm_fn=hallucinating_llm)
    stats = run_orchestrator(
        db_path,
        handlers={"agent_votes": handler},
        evaluator=evaluate_vote_extraction,
        max_jobs=5,
    )
    assert stats["quarantined"] == 1
    assert stats["approved"] == 0
