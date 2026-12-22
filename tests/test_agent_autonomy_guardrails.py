from __future__ import annotations

import sqlite3
from pathlib import Path

from civicpulse.agents.swarm_handlers import _run_pre_gate_hygiene, parse_intake_jurisdiction
from civicpulse.pipeline.validators import clean_district, sanitize_contact_field, validate_roster_batch


def test_roster_validator_rejects_staff_and_sanitizes_contacts_and_districts():
    source = (
        "Phil Lund Mayor At-Large\n"
        "Amy Schmisseur Mayor Pro Tem At-Large\n"
        "Laurel Lutz Council Member At-Large (virtual)\n"
        "Laura Takmajian Shafer Specialist/Mgr., Building Monitor 720-561-5114\n"
    )
    members = [
        {"name": "Phil Lund", "role": "Mayor", "district": "At-Large", "email": "Not provided", "phone": "N/A"},
        {"name": "Amy Schmisseur", "role": "Mayor Pro Tem", "district": "719-555-0101", "email": "none", "phone": ""},
        {"name": "Laurel Lutz", "role": "Council Member", "district": "At-Large (virtual)", "email": "llutz@example.gov", "phone": "(970) 555-0199"},
        {"name": "Laura Takmajian Shafer", "role": "Specialist/Mgr., Building Monitor", "district": "720-561-5114", "email": "", "phone": ""},
    ]

    rep = validate_roster_batch(members, source_text=source, min_seats=1, max_seats=15)
    assert rep.ok is True
    assert rep.needs_review is False
    names = [m["name"] for m in rep.accepted]
    assert names == ["Phil Lund", "Amy Schmisseur", "Laurel Lutz"]
    assert any(r["reject_reason"] == "non_elected_role" for r in rep.rejected)

    by_name = {m["name"]: m for m in rep.accepted}
    assert by_name["Phil Lund"]["email"] == ""
    assert by_name["Phil Lund"]["phone"] == ""
    assert by_name["Amy Schmisseur"]["district"] == "At-Large"
    assert by_name["Amy Schmisseur"]["phone"] == "719-555-0101"
    assert by_name["Laurel Lutz"]["district"] == "At-Large"
    assert by_name["Laurel Lutz"]["email"] == "llutz@example.gov"


def test_roster_validator_flags_duplicate_active_mayors():
    source = "Phil Lund Mayor\nFred Toney Mayor\nJeremy Reeves Council Member"
    members = [
        {"name": "Phil Lund", "role": "Mayor", "district": "At-Large"},
        {"name": "Fred Toney", "role": "Mayor", "district": "At-Large"},
        {"name": "Jeremy Reeves", "role": "Council Member", "district": "District 1"},
    ]
    rep = validate_roster_batch(members, source_text=source, min_seats=1, max_seats=15)
    assert rep.needs_review is True
    assert rep.ok is False
    assert any("Multiple active Mayors" in r for r in rep.review_reasons)


def test_parse_intake_jurisdiction_supports_nationwide_states():
    name, state, level, jid = parse_intake_jurisdiction("Austin, TX")
    assert (name, state, level) == ("Austin", "TX", "city")
    assert jid == "ocd-division/country:us/state:tx/place:austin"

    name2, state2, level2, jid2 = parse_intake_jurisdiction("Travis County, TX")
    assert state2 == "TX"
    assert level2 == "county"
    assert "state:tx/county:" in jid2

    name3, state3, level3, jid3 = parse_intake_jurisdiction(
        "Austin ISD", details="Address / Map lookup: 1111 W 6th St, Austin, TX 78703"
    )
    assert state3 == "TX"
    assert level3 == "school_district"
    assert "state:tx/school_district:" in jid3

    name4, state4, level4, jid4 = parse_intake_jurisdiction("Steamboat Springs")
    assert state4 == "CO"
    assert jid4 == "ocd-division/country:us/state:co/place:steamboat_springs"

    name5, state5, level5, jid5 = parse_intake_jurisdiction(
        "Spokane City Council", raw_jid="ocd-division/country:us/state:wa/place:spokane"
    )
    assert state5 == "WA"
    assert jid5 == "ocd-division/country:us/state:wa/place:spokane"


def test_pre_gate_hygiene_self_heals_contacts_districts_and_phantom_absences(tmp_path: Path):
    db = tmp_path / "gate_hygiene.db"
    jid = "ocd-division/country:us/state:tx/place:austin"
    conn = sqlite3.connect(str(db))
    conn.executescript(
        """
        CREATE TABLE entities (
            ocd_person_id TEXT PRIMARY KEY,
            jurisdiction_id TEXT,
            name TEXT,
            district TEXT,
            email TEXT,
            phone TEXT
        );
        CREATE TABLE events (
            event_id TEXT PRIMARY KEY,
            jurisdiction_id TEXT,
            yes_count INTEGER,
            no_count INTEGER,
            abstain_count INTEGER
        );
        CREATE TABLE entity_actions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            event_id TEXT,
            entity_id TEXT,
            action_type TEXT,
            value TEXT
        );
        """
    )
    conn.execute(
        "INSERT INTO entities VALUES ('p1', ?, 'Alice One', 'At-Large (virtual)', 'Not provided', 'N/A')",
        (jid,),
    )
    conn.execute("INSERT INTO events VALUES ('ev1', ?, 7, 0, 0)", (jid,))
    conn.execute("INSERT INTO entity_actions (event_id, entity_id, action_type, value) VALUES ('ev1', 'p1', 'vote', 'Absent')")
    conn.execute("INSERT INTO entity_actions (event_id, entity_id, action_type, value) VALUES ('ev1', 'p2', 'vote', 'Absent')")
    conn.commit()
    conn.close()

    fixed = _run_pre_gate_hygiene(db, jid)
    assert fixed == {"placeholder_contacts": 1, "virtual_districts": 1, "phantom_absent_votes": 2}

    conn = sqlite3.connect(str(db))
    ent = conn.execute("SELECT district, email, phone FROM entities WHERE ocd_person_id = 'p1'").fetchone()
    remaining_acts = conn.execute("SELECT COUNT(*) FROM entity_actions WHERE event_id = 'ev1'").fetchone()[0]
    conn.close()

    assert ent == ("At-Large", "", "")
    assert remaining_acts == 0
    assert sanitize_contact_field("Not provided", "phone") == ""
    assert clean_district("District 3 (remote)") == "District 3"
