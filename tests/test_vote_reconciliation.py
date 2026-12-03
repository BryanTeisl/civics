from __future__ import annotations

from civicpulse.pipeline.worker import _normalize_vote_value, _reconcile_vote_counts


def test_normalize_vote_value_strict():
    assert _normalize_vote_value("Aye") == "Yes"
    assert _normalize_vote_value("Yes (with comment)") == "Yes"
    assert _normalize_vote_value("Nay") == "No"
    assert _normalize_vote_value("Recused (conflict)") == "Abstain"
    assert _normalize_vote_value("Abstained") == "Abstain"
    assert _normalize_vote_value("Excused Absence") == "Absent"
    assert _normalize_vote_value("Present") is None
    assert _normalize_vote_value("") is None


def test_reconcile_preserves_unattributed_absence():
    y, n, ab, ms, status, notes = _reconcile_vote_counts(
        (6, 0, 0, 1),
        [{"vote_val": "Yes"}] * 6,
    )
    assert (y, n, ab, ms) == (6, 0, 0, 1)
    assert status == "verified"
    assert "unattributed_absent=1" in notes


def test_reconcile_allows_partial_roll_call_capture():
    y, n, ab, ms, status, notes = _reconcile_vote_counts(
        (9, 0, 0, 0),
        [{"vote_val": "Yes"}] * 6,
    )
    assert (y, n, ab, ms) == (9, 0, 0, 0)
    assert status == "verified"
    assert "partial_roll_call" in notes


def test_reconcile_flags_contradiction_without_overwriting():
    y, n, ab, ms, status, notes = _reconcile_vote_counts(
        (6, 0, 0, 1),
        [{"vote_val": "Yes"}] * 7,
    )
    assert (y, n, ab, ms) == (6, 0, 0, 1)
    assert status == "needs_review"
    assert "tally_contradiction" in notes


def test_reconcile_derives_when_header_omitted():
    y, n, ab, ms, status, notes = _reconcile_vote_counts(
        (0, 0, 0, 0),
        [{"vote_val": "Yes"}] * 5 + [{"vote_val": "No"}, {"vote_val": "Absent"}],
    )
    assert (y, n, ab, ms) == (5, 1, 0, 1)
    assert status == "verified"
    assert notes == ""
