from __future__ import annotations

from civicpulse.agents.evaluator import evaluate_roster_extraction
from civicpulse.pipeline.validators import (
    is_hard_synthetic_name,
    is_institutional_name,
    validate_roster_batch,
)


def test_institutional_names_are_hard_rejected_while_real_officials_pass():
    for bogus in [
        "Boulder County Board of County Commissioners",
        "Fort Collins City Council",
        "Poudre School District Board of Education",
        "City of Denver",
        "Planning Commission",
    ]:
        assert is_institutional_name(bogus) is True
        assert is_hard_synthetic_name(bogus) is True

    for real in ["Ashley Stoltzmann", "Claire Levy", "Marta Loachamin"]:
        assert is_institutional_name(real) is False
        assert is_hard_synthetic_name(real) is False


def test_validate_roster_batch_blocks_governing_body_extraction():
    source = "Boulder County Board of County Commissioners: Ashley Stoltzmann, Claire Levy, Marta Loachamin."
    res = validate_roster_batch(
        [
            {"name": "Boulder County Board of County Commissioners"},
            {"name": "Ashley Stoltzmann"},
            {"name": "Claire Levy"},
            {"name": "Marta Loachamin"},
        ],
        source_text=source,
    )
    accepted_names = [m["name"] for m in res.accepted]
    assert "Boulder County Board of County Commissioners" not in accepted_names
    assert accepted_names == ["Ashley Stoltzmann", "Claire Levy", "Marta Loachamin"]


def test_evaluate_roster_extraction_quarantines_under_minimum_or_org_names():
    ok_low, reason_low = evaluate_roster_extraction(
        {"job_type": "agent_roster"},
        {"status": "ok", "extracted_count": 1, "added": ["Ashley Stoltzmann"]},
    )
    assert ok_low is False
    assert "below minimum" in reason_low

    ok_org, reason_org = evaluate_roster_extraction(
        {"job_type": "agent_roster"},
        {"status": "ok", "extracted_count": 3, "added": ["Boulder County Board of County Commissioners"]},
    )
    assert ok_org is False
    assert "Non-person" in reason_org

    ok_good, _ = evaluate_roster_extraction(
        {"job_type": "agent_roster"},
        {"status": "ok", "extracted_count": 3, "added": ["Ashley Stoltzmann", "Claire Levy", "Marta Loachamin"]},
    )
    assert ok_good is True
