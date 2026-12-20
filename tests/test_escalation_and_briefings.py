from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from civicpulse.agents.vote_repair_judge import repair_needs_review_events
from civicpulse.pipeline.scale_agenda_previews import (
    evaluate_agenda_summary,
    summarize_agenda_item_gated,
)


def test_vote_repair_judge_escalates_from_local_to_flash_on_eval_reject(tmp_path: Path) -> None:
    db = tmp_path / "esc.db"
    conn = sqlite3.connect(str(db))
    conn.executescript(
        """
        CREATE TABLE documents (doc_id INTEGER PRIMARY KEY, raw_text TEXT);
        CREATE TABLE entities (ocd_person_id TEXT PRIMARY KEY, jurisdiction_id TEXT, name TEXT, active INTEGER DEFAULT 1);
        CREATE TABLE events (
            event_id TEXT PRIMARY KEY, jurisdiction_id TEXT, doc_id INTEGER, meeting_date TEXT,
            title TEXT, event_type TEXT, outcome TEXT, yes_count INTEGER, no_count INTEGER,
            abstain_count INTEGER, absent_count INTEGER, vote_margin INTEGER, impact_score REAL,
            qa_status TEXT, qa_notes TEXT
        );
        CREATE TABLE entity_actions (
            action_id INTEGER PRIMARY KEY AUTOINCREMENT, event_id TEXT, entity_id TEXT,
            action_type TEXT, value TEXT, is_pivotal INTEGER DEFAULT 0
        );
        INSERT INTO documents VALUES (1, 'Ordinance No. 22 passed 2-0. Ayes: Anna Stout, Cody Kennedy.');
        INSERT INTO entities VALUES
            ('p1', 'ocd-division/country:us/state:co/place:gj', 'Anna Stout', 1),
            ('p2', 'ocd-division/country:us/state:co/place:gj', 'Cody Kennedy', 1);
        INSERT INTO events VALUES
            ('ev1', 'ocd-division/country:us/state:co/place:gj', 1, '2026-12-01',
             'Ordinance No. 22', 'ordinance', 'Passed', 1, 0, 0, 0, 1, 50.0, 'needs_review', 'named_votes_exceed_tally');
        INSERT INTO entity_actions (event_id, entity_id, action_type, value) VALUES
            ('ev1', 'p1', 'vote', 'Yes'), ('ev1', 'p2', 'vote', 'Yes');
        """
    )
    conn.commit()
    conn.close()

    def bad_local(_prompt: str, _model: str) -> str:
        # Still contradictory (2 named Yes > yes_count=1) -> rejected by deterministic evaluator
        return json.dumps({
            "found_in_excerpt": True,
            "outcome": "Passed",
            "yes_count": 1,
            "no_count": 0,
            "abstain_count": 0,
            "absent_count": 0,
            "votes": [{"name": "Anna Stout", "vote": "Yes"}, {"name": "Cody Kennedy", "vote": "Yes"}],
            "reason": "still wrong",
        })

    def good_flash(_prompt: str) -> str:
        return json.dumps({
            "found_in_excerpt": True,
            "outcome": "Passed",
            "yes_count": 2,
            "no_count": 0,
            "abstain_count": 0,
            "absent_count": 0,
            "votes": [{"name": "Anna Stout", "vote": "Yes"}, {"name": "Cody Kennedy", "vote": "Yes"}],
            "reason": "Reconciled 2-0 roll call from excerpt.",
        })

    res = repair_needs_review_events(db, limit=5, dry_run=False, llm_fn=bad_local, flash_fn=good_flash)
    assert res["repaired"] == 1
    assert res["repaired_local"] == 0
    assert res["repaired_flash"] == 1

    conn = sqlite3.connect(str(db))
    row = conn.execute("SELECT yes_count, qa_status, qa_notes FROM events WHERE event_id='ev1'").fetchone()
    conn.close()
    assert row[0] == 2
    assert row[1] == "verified"
    assert "gemini_flash" in row[2]


def test_evaluate_agenda_summary_blocks_hallucinated_numbers_and_escalates() -> None:
    source = "Ordinance No. 45 approves a $2.5 million water main replacement project on Main Street."

    ok_bad_dollar, r1 = evaluate_agenda_summary(
        "Ordinance No. 45 spends $99 million to rebuild the downtown airport.", source
    )
    assert not ok_bad_dollar and "ungrounded_dollar" in r1

    ok_bad_ord, r2 = evaluate_agenda_summary(
        "Ordinance No. 999 updates city water main infrastructure on Main Street.", source
    )
    assert not ok_bad_ord and "ungrounded_measure_number" in r2

    ok_good, _ = evaluate_agenda_summary(
        "Ordinance No. 45 funds a $2.5 million water main replacement project along Main Street.", source
    )
    assert ok_good

    # Escalation ladder: local hallucinates $99 million -> evaluator rejects -> Flash succeeds
    summary, src = summarize_agenda_item_gated(
        "Fort Collins City Council",
        "Ordinance No. 45 Water Main Replacement",
        source,
        local_fn=lambda *_: "Ordinance No. 45 allocates $99 million for water pipes.",
        flash_fn=lambda *_: "Ordinance No. 45 approves $2.5 million to replace water mains on Main Street.",
    )
    assert src == "gemini_flash"
    assert "$2.5 million" in summary
