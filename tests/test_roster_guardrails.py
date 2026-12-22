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
        "Grand Junction Fire Department",
        "Denver Police Department",
        "Public Works Division",
        "Metro Water District",
        "Office of the City Manager",
    ]:
        assert is_institutional_name(bogus) is True
        assert is_hard_synthetic_name(bogus) is True

    for real in ["Ashley Stoltzmann", "Claire Levy", "Marta Loachamin", "Anna Stout", "Cody Kennedy"]:
        assert is_institutional_name(real) is False
        assert is_hard_synthetic_name(real) is False


def test_validate_roster_batch_blocks_departments_and_non_elected_roles():
    source = (
        "Council: Anna Stout, Cody Kennedy, Jason Nguyen. "
        "Staff: Grand Junction Fire Department, Chris Taylor (City Manager)."
    )
    res = validate_roster_batch(
        [
            {"name": "Grand Junction Fire Department", "role": "Fire Department"},
            {"name": "Chris Taylor", "role": "City Manager"},
            {"name": "Anna Stout", "role": "Councilmember"},
            {"name": "Cody Kennedy", "role": "Councilmember"},
            {"name": "Jason Nguyen", "role": "Councilmember"},
        ],
        source_text=source,
    )
    accepted_names = [m["name"] for m in res.accepted]
    assert accepted_names == ["Anna Stout", "Cody Kennedy", "Jason Nguyen"]
    reasons = {r["name"]: r["reject_reason"] for r in res.rejected}
    assert reasons["Grand Junction Fire Department"] == "hard_synthetic_or_incomplete_name"
    assert reasons["Chris Taylor"] == "non_elected_role"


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


def test_roster_sync_escalates_to_flash_when_local_ollama_returns_empty():
    import json
    from unittest.mock import MagicMock, patch
    from civicpulse.pipeline.roster_sync import _extract_roster_via_ollama

    text = (
        "Regular City Council Meeting Minutes. Roll Call: Those present were Mayor Chris Nichols "
        "and Councilmembers Michelle Gottschall, Derek Duran, Randy Looper, Joe Herod, and Luke Tucker. "
        "City Staff present were City Manager KC Hume and City Clerk Katie Carmody."
    )
    ollama_empty = MagicMock()
    ollama_empty.raise_for_status = MagicMock()
    ollama_empty.json.return_value = {"response": json.dumps({"members": []})}

    flash_payload = json.dumps(
        {
            "members": [
                {"name": "Chris Nichols", "role": "Mayor", "district": "At-Large"},
                {"name": "Michelle Gottschall", "role": "Council Member", "district": "At-Large"},
                {"name": "Derek Duran", "role": "Council Member", "district": "At-Large"},
                {"name": "KC Hume", "role": "City Manager", "district": "At-Large"},
            ]
        }
    )

    with patch("civicpulse.pipeline.roster_sync.requests.post", return_value=ollama_empty), patch(
        "civicpulse.agents.flash_fallback.is_flash_available", return_value=True
    ), patch("civicpulse.agents.flash_fallback.call_gemini_flash", return_value=flash_payload) as mock_flash:
        members = _extract_roster_via_ollama(text, "Craig City Council", "https://example.org/craig.pdf")

    assert mock_flash.call_args.kwargs.get("json_mode") is True
    names = [m["name"] for m in members]
    assert names == ["Chris Nichols", "Michelle Gottschall", "Derek Duran"]
    assert "KC Hume" not in names
