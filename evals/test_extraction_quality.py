import json
import time
from pathlib import Path
import pytest
from deepeval import assert_test
from deepeval.metrics import FaithfulnessMetric
from deepeval.models import GeminiModel
from deepeval.test_case import LLMTestCase

from civicpulse.agents.flash_fallback import get_flash_model_name, get_gemini_api_key
from civicpulse.pipeline.worker import _call_ollama_extract

GOLDEN_PATH = Path("evals/golden_dataset.jsonl")
VALID_TYPES = {"ordinance", "resolution", "budget", "motion", "consent"}
VALID_OUTCOMES = {"Passed", "Failed", "Tabled", "Recorded"}

_EXTRACTION_CACHE: dict[int, list] = {}


def load_golden_cases():
    if not GOLDEN_PATH.exists():
        return []
    with GOLDEN_PATH.open("r", encoding="utf-8-sig") as f:
        return [json.loads(line) for line in f if line.strip()]


def get_extracted(case: dict) -> list:
    v = case["vars"]
    doc_id = v["doc_id"]
    if doc_id not in _EXTRACTION_CACHE:
        _EXTRACTION_CACHE[doc_id] = _call_ollama_extract(
            raw_text=v["source_text"],
            title=v.get("title") or "",
            roster_names=v.get("roster_names") or [],
        )
    return _EXTRACTION_CACHE[doc_id]


@pytest.mark.parametrize("case", load_golden_cases(), ids=lambda c: f"doc_{c['vars']['doc_id']}")
def test_extraction_contract(case):
    """Deterministic checks: schema enums, Strict Vote Rule #4, and voter grounding."""
    v = case["vars"]
    events = get_extracted(case)
    assert isinstance(events, list), "Extractor did not return a list of events"

    haystack = (v["source_text"] + " " + v.get("roster_hint", "")).lower()

    for ev in events:
        assert isinstance(ev.get("title"), str) and ev["title"].strip(), f"Missing title: {ev}"
        assert ev.get("event_type") in VALID_TYPES, f"Invalid event_type: {ev.get('event_type')}"
        assert ev.get("outcome") in VALID_OUTCOMES, f"Invalid outcome: {ev.get('outcome')}"

        votes = ev.get("votes") or []
        tally = {"Yes": 0, "No": 0, "Abstain": 0, "Absent": 0}
        for vote_row in votes:
            val = vote_row.get("vote")
            if val in tally:
                tally[val] += 1

            parts = (vote_row.get("name") or "").strip().lower().split()
            last_name = parts[-1] if parts else ""
            assert last_name and last_name in haystack, (
                f"Ungrounded voter '{vote_row.get('name')}' not found in source text or roster"
            )

        assert tally["Yes"] <= (ev.get("yes_count") or 0), f"Yes votes exceed yes_count: {ev}"
        assert tally["No"] <= (ev.get("no_count") or 0), f"No votes exceed no_count: {ev}"
        assert tally["Abstain"] <= (ev.get("abstain_count") or 0), f"Abstain votes exceed abstain_count: {ev}"
        assert tally["Absent"] <= (ev.get("absent_count") or 0), f"Absent votes exceed absent_count: {ev}"


@pytest.mark.parametrize("case", load_golden_cases(), ids=lambda c: f"doc_{c['vars']['doc_id']}")
def test_ground_truth_tallies(case):
    """Zero-API check against hand-verified expected events & vote tallies."""
    expected = case.get("expected") or {}
    if not expected.get("_verified"):
        pytest.skip("Set expected._verified = true in golden_dataset.jsonl to enable")

    exp_events = expected.get("events") or []
    got_events = get_extracted(case)

    assert len(got_events) == len(exp_events), (
        f"Event count mismatch: got {len(got_events)}, expected {len(exp_events)}"
    )

    exp_tallies = sorted(
        (e.get("outcome"), e.get("yes_count", 0), e.get("no_count", 0), e.get("abstain_count", 0))
        for e in exp_events
    )
    got_tallies = sorted(
        (e.get("outcome"), e.get("yes_count", 0), e.get("no_count", 0), e.get("abstain_count", 0))
        for e in got_events
    )
    assert got_tallies == exp_tallies, f"Tally mismatch: got {got_tallies}, expected {exp_tallies}"


@pytest.mark.flaky(reruns=2, reruns_delay=45, only_rerun=["ServerError", "ClientError"])
@pytest.mark.parametrize("case", load_golden_cases(), ids=lambda c: f"doc_{c['vars']['doc_id']}")
def test_extraction_faithfulness(case):
    """LLM-as-a-judge semantic check via Gemini."""
    v = case["vars"]
    events = get_extracted(case)

    test_case = LLMTestCase(
        input=(
            f"Extract formal legislative events, vote tallies, and individual member votes "
            f"for {v['jurisdiction_name']} ({v.get('title') or ''})."
        ),
        actual_output=json.dumps({"events": events}, ensure_ascii=False),
        retrieval_context=[v["source_text"]],
    )

    api_key = get_gemini_api_key()
    if not api_key:
        pytest.skip("Set GEMINI_API_KEY to run DeepEval FaithfulnessMetric")
    judge = GeminiModel(model=get_flash_model_name(), api_key=api_key)
    metric = FaithfulnessMetric(threshold=0.80, model=judge, include_reason=True)
    assert_test(test_case, [metric])

    time.sleep(50)

