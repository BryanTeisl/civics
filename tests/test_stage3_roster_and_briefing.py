from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from civicpulse.agents.briefing_agent import compute_what_changed, link_bill_lifecycles, run_briefing_agent
from civicpulse.agents.cli_dispatch import hydrate_job_payload
from civicpulse.agents.local_runner import RunnerConfig
from civicpulse.agents.roster_agent import compute_roster_diff, run_roster_agent


def test_roster_agent_filters_synthetic_and_guards_deactivation(tmp_path: Path):
    db_path = tmp_path / "roster.db"
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE entities (
            ocd_person_id TEXT PRIMARY KEY,
            jurisdiction_id TEXT,
            name TEXT,
            role TEXT,
            district TEXT,
            email TEXT,
            phone TEXT,
            website_url TEXT,
            active INTEGER
        );
        INSERT INTO entities VALUES ('ocd-person/fc-old', 'jur:fc', 'Old Departed Member', 'Councilmember', 'Ward 1', '', '', '', 1);
        INSERT INTO entities VALUES ('ocd-person/fc-keep', 'jur:fc', 'Jane Keep', 'Councilmember', 'Ward 2', '', '', '', 1);
        """
    )
    conn.commit()
    conn.close()

    existing = [
        {"ocd_person_id": "ocd-person/fc-old", "name": "Old Departed Member", "role": "Councilmember", "district": "Ward 1", "active": 1},
        {"ocd_person_id": "ocd-person/fc-keep", "name": "Jane Keep", "role": "Councilmember", "district": "Ward 2", "active": 1},
    ]

    # Guard prevents deactivating when fewer than 3 seats are proposed
    guarded = compute_roster_diff(existing, [{"name": "Jane Keep"}], deactivate_missing=True, min_active_guard=3)
    assert guarded["deactivate"] == []

    def fake_llm(prompt: str, cfg: RunnerConfig) -> str:
        return json.dumps({
            "members": [
                {"name": "Jane Keep", "role": "Councilmember", "district": "Ward 2", "email": "jkeep@example.gov"},
                {"name": "New Member One", "role": "Councilmember", "district": "Ward 3", "email": "n1@example.gov"},
                {"name": "New Member Two", "role": "Councilmember", "district": "Ward 4", "email": "n2@example.gov"},
                {"name": "John Doe", "role": "Councilmember", "district": "Ward 5"},
            ]
        })

    res = run_roster_agent(
        jurisdiction_id="jur:fc",
        jurisdiction_name="Test Council",
        existing_entities=existing,
        source_text="Council roster: Jane Keep (Ward 2), New Member One (Ward 3), New Member Two (Ward 4).",
        deactivate_missing=True,
        dry_run=False,
        db_path=db_path,
        config=RunnerConfig.from_env("laptop"),
        llm_fn=fake_llm,
    )
    assert res.status == "ok"
    assert res.added == ["New Member One", "New Member Two"]
    assert res.deactivated == ["Old Departed Member"]
    assert any(r.get("name") == "John Doe" for r in res.rejected)

    c = sqlite3.connect(str(db_path))
    active_flag = c.execute("SELECT active FROM entities WHERE ocd_person_id = 'ocd-person/fc-old'").fetchone()[0]
    c.close()
    assert active_flag == 0


def test_briefing_agent_computes_diff_links_lifecycles_and_hydrates(tmp_path: Path):
    diff_msg = compute_what_changed(
        "Allows 35-foot building height along Main Street.",
        "Allows 45-foot building height along Main Street. Requires ground-floor retail on corners.",
    )
    assert "45-foot" in diff_msg or "ground-floor retail" in diff_msg

    evs = [
        {"event_id": "e1", "meeting_date": "2026-10-01", "title": "First Reading of Ordinance No. 2026-10", "outcome": "Passed"},
        {"event_id": "e2", "meeting_date": "2026-10-15", "title": "Second Reading of Ordinance No. 2026-10", "outcome": "Adopted"},
    ]
    chains = link_bill_lifecycles(evs)
    assert len(chains) == 1
    assert chains[0]["stage_count"] == 2

    def fake_llm(prompt: str, cfg: RunnerConfig) -> str:
        return json.dumps({
            "items": [{
                "title": "Second Reading of Ordinance No. 2026-10",
                "plain_summary": "Sets final building height and retail rules on Main Street.",
                "what_changed": diff_msg,
                "evidence_quote": "Second Reading of Ordinance No. 2026-10",
            }]
        })

    res = run_briefing_agent(
        jurisdiction_id="ocd-division/country:us/state:co/school_district:poudre_r1",
        jurisdiction_name="Poudre School District Board of Education",
        upcoming_meetings=[{
            "meeting_date": "2026-12-10",
            "meeting_title": "Regular Board Meeting",
            "agenda_text": "Second Reading of Ordinance No. 2026-10 on Main Street development.",
        }],
        historical_events=evs,
        prior_reading_text="Allows 35-foot building height along Main Street.",
        current_reading_text="Allows 45-foot building height along Main Street. Requires ground-floor retail on corners.",
        out_dir=tmp_path / "briefings",
        dry_run=False,
        config=RunnerConfig.from_env("laptop"),
        llm_fn=fake_llm,
    )
    assert res.status == "ok"
    assert len(res.previews) == 1
    assert len(res.lifecycles) == 1
    assert (tmp_path / "briefings" / "poudre_r1_briefing.json").exists()

    db = tmp_path / "b_hyd.db"
    conn = sqlite3.connect(str(db))
    conn.executescript(
        """
        CREATE TABLE jurisdictions (ocd_division_id TEXT PRIMARY KEY, name TEXT, portal_url TEXT, adapter_type TEXT);
        CREATE TABLE events (event_id TEXT PRIMARY KEY, jurisdiction_id TEXT, meeting_date TEXT, title TEXT, outcome TEXT, topic TEXT);
        INSERT INTO jurisdictions VALUES ('ocd-division/country:us/state:co/school_district:poudre_r1', 'Poudre SD', 'https://psdschools.org', 'diligent');
        INSERT INTO events VALUES ('ev1', 'ocd-division/country:us/state:co/school_district:poudre_r1', '2026-11-01', 'Budget Policy', 'Adopted', 'Budget');
        """
    )
    conn.commit()
    conn.close()
    h = hydrate_job_payload(db, {"job_type": "agent_briefing", "jurisdiction_id": "ocd-division/country:us/state:co/school_district:poudre_r1", "payload_json": "{}"})
    assert len(json.loads(h["payload_json"])["historical_events"]) == 1
