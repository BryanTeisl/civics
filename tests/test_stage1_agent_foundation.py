from __future__ import annotations

import json
from typing import List

import pytest
from pydantic import BaseModel, Field

from civicpulse.agents.local_runner import RunnerConfig, run_structured_agent
from civicpulse.pipeline.validators import (
    clean_person_name,
    is_hard_synthetic_name,
    is_high_risk_name,
    match_vote_to_active_roster,
    validate_prompt_hygiene,
    validate_roster_batch,
    validate_seat_count,
    validate_vote_records,
)


class ExtractedFact(BaseModel):
    title: str
    evidence_quote: str = Field(..., min_length=3)


class FactBatch(BaseModel):
    items: List[ExtractedFact]


class UnsafeNoEvidenceSchema(BaseModel):
    title: str


def test_name_cleaning_and_risk_tiers():
    assert clean_person_name("Council Member Laurel Lutz (virtual)") == "Laurel Lutz"
    assert clean_person_name("Mayor Emily Francis") == "Emily Francis"

    assert is_hard_synthetic_name("Placeholder Member") is True
    assert is_hard_synthetic_name("Vacant") is True
    assert is_hard_synthetic_name("Michael Brown") is False

    assert is_high_risk_name("Michael Brown") is True
    assert is_high_risk_name("Jane Doe") is True
    assert is_high_risk_name("Emily Francis") is False


def test_real_grounded_person_with_common_name_is_accepted_and_flagged():
    page_text = "Councilmembers: Ashley Stoltzmann, Claire Levy, and Michael Brown."
    raw_members = [
        {"name": "Commissioner Ashley Stoltzmann"},
        {"name": "Claire Levy (virtual)"},
        {"name": "Michael Brown"},
        {"name": "Jane Doe"},  # not in page_text -> rejected as ungrounded
    ]
    report = validate_roster_batch(raw_members, source_text=page_text, min_seats=3, max_seats=15)
    assert report.ok is True
    assert report.needs_review is False
    assert [m["name"] for m in report.accepted] == [
        "Ashley Stoltzmann",
        "Claire Levy",
        "Michael Brown",
    ]
    assert [f["name"] for f in report.flagged_for_review] == ["Michael Brown"]
    assert [r["reject_reason"] for r in report.rejected] == ["not_grounded_in_source_text"]


def test_verified_allowlist_clears_common_name_without_flags():
    page_text = "Councilmembers: Ashley Stoltzmann, Claire Levy, and Michael Brown."
    report = validate_roster_batch(
        [{"name": "Ashley Stoltzmann"}, {"name": "Claire Levy"}, {"name": "Michael Brown"}],
        source_text=page_text,
        verified_allowlist={"Michael Brown"},
    )
    assert report.ok is True
    assert report.flagged_for_review == []


def test_watchlist_cluster_quarantines_entire_batch():
    page_text = "Mock page with Jane Doe, John Smith, and Sarah White."
    report = validate_roster_batch(
        [{"name": "Jane Doe"}, {"name": "John Smith"}, {"name": "Sarah White"}],
        source_text=page_text,
    )
    assert report.ok is False
    assert report.needs_review is True
    assert any("cluster" in r.lower() for r in report.review_reasons)


def test_seat_count_bounds_and_overrides():
    assert validate_seat_count(7, min_seats=3, max_seats=15).ok is True
    assert validate_seat_count(2, min_seats=3, max_seats=15).ok is False
    override_res = validate_seat_count(
        19,
        jurisdiction_id="ocd-division/country:us/state:co/place:custom",
        bounds_overrides={"ocd-division/country:us/state:co/place:custom": (3, 20)},
    )
    assert override_res.ok is True


def test_active_official_with_common_name_votes_match_cleanly():
    active_roster = [
        {"ocd_person_id": "ocd-person/co_1", "name": "Michael Brown", "active": 1},
        {"ocd_person_id": "ocd-person/co_2", "name": "Emily Francis", "active": 1},
        {"ocd_person_id": "ocd-person/co_old", "name": "Former Member", "active": 0},
    ]
    assert match_vote_to_active_roster("Councilmember Brown", active_roster) == "ocd-person/co_1"
    assert match_vote_to_active_roster("Former Member", active_roster) is None

    report = validate_vote_records(
        [
            {"name": "Michael Brown", "vote": "Yes"},
            {"name": "Placeholder Member", "vote": "Yes"},
            {"name": "Former Member", "vote": "No"},
        ],
        active_roster,
    )
    assert len(report.matched) == 1
    assert report.matched[0]["entity_id"] == "ocd-person/co_1"
    assert [r["reject_reason"] for r in report.rejected] == [
        "hard_synthetic_name",
        "unknown_or_inactive_entity",
    ]


def test_prompt_hygiene_and_evidence_schema_guards():
    with pytest.raises(ValueError, match="Prompt hygiene violation"):
        validate_prompt_hygiene("Extract council members, e.g. Jane Doe.")

    with pytest.raises(ValueError, match="must include at least one grounding field"):
        run_structured_agent(
            "Extract the title.",
            UnsafeNoEvidenceSchema,
            llm_fn=lambda p, c: '{"title": "Test"}',
        )


def test_local_runner_retries_with_validation_feedback_then_succeeds():
    prompts_seen: List[str] = []
    responses = [
        "not valid json {",
        json.dumps({"items": [{"title": "Ord 12", "evidence_quote": ""}]}),
        json.dumps({"items": [{"title": "Ord 12", "evidence_quote": "Ordinance 12 passed 6-1"}]}),
    ]

    def fake_llm(prompt: str, cfg: RunnerConfig) -> str:
        prompts_seen.append(prompt)
        return responses[len(prompts_seen) - 1]

    res = run_structured_agent(
        "Extract ordinances from meeting text.",
        FactBatch,
        config=RunnerConfig.from_env("laptop"),
        max_retries=2,
        llm_fn=fake_llm,
    )
    assert res.ok is True
    assert res.attempts == 3
    assert "PREVIOUS OUTPUT FAILED VALIDATION" in prompts_seen[1]


def test_local_runner_marks_needs_review_after_exhausting_retries():
    res = run_structured_agent(
        "Extract ordinances from meeting text.",
        FactBatch,
        config=RunnerConfig.from_env("laptop"),
        max_retries=2,
        llm_fn=lambda p, c: '{"items": "wrong_type"}',
    )
    assert res.ok is False
    assert res.status == "needs_review"
    assert res.attempts == 3


def test_laptop_profile_defaults(monkeypatch):
    monkeypatch.delenv("OLLAMA_MODEL", raising=False)
    monkeypatch.delenv("OLLAMA_NUM_CTX", raising=False)
    monkeypatch.delenv("OLLAMA_NUM_THREAD", raising=False)
    cfg = RunnerConfig.from_env("laptop")
    assert cfg.model == "qwen2.5:1.5b"
    assert cfg.num_ctx == 2048
    assert cfg.num_thread == 4
