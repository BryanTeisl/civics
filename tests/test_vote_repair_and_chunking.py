from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from unittest.mock import MagicMock, patch

from civicpulse.agents.vote_repair_judge import (
    evaluate_repaired_vote,
    find_event_context_snippet,
    repair_needs_review_events,
)
from civicpulse.pipeline.worker import _call_ollama_extract, chunk_meeting_text


def test_chunk_meeting_text_splits_long_minutes_on_legislative_sections() -> None:
    short = "ORDINANCE NO. 1\nPassed 7-0."
    assert chunk_meeting_text(short, max_chars=500, max_chunks=3) == [short]

    sec1 = "ORDINANCE NO. 10\n" + ("Discussion of housing code. " * 25)
    sec2 = "RESOLUTION NO. 20\n" + ("Approval of water contract. " * 25)
    sec3 = "ORDINANCE NO. 30\n" + ("Transit budget amendment. " * 25)
    long_doc = f"{sec1}\n\n{sec2}\n\n{sec3}"

    chunks = chunk_meeting_text(long_doc, max_chars=900, max_chunks=3)
    assert len(chunks) == 3
    assert "ORDINANCE NO. 10" in chunks[0]
    assert "RESOLUTION NO. 20" in chunks[1]
    assert "ORDINANCE NO. 30" in chunks[2]


def test_call_ollama_extract_deduplicates_across_chunks() -> None:
    sec1 = "ORDINANCE NO. 10\n" + ("A " * 500)
    sec2 = "ORDINANCE NO. 20\n" + ("B " * 500)
    long_doc = f"{sec1}\n\n{sec2}"

    r1 = MagicMock()
    r1.json.return_value = {
        "response": json.dumps({"events": [{"title": "Ordinance No. 10", "outcome": "Passed"}]})
    }
    r1.raise_for_status = MagicMock()
    r2 = MagicMock()
    r2.json.return_value = {
        "response": json.dumps({
            "events": [
                {"title": "Ordinance No. 10", "outcome": "Passed"},  # duplicate across chunks
                {"title": "Ordinance No. 20", "outcome": "Passed"},
            ]
        })
    }
    r2.raise_for_status = MagicMock()

    with patch("civicpulse.pipeline.worker.LLM_PROMPT_CHARS", 1200), patch(
        "civicpulse.pipeline.worker.OLLAMA_MAX_CHUNKS", 3
    ), patch("civicpulse.pipeline.worker.requests.post", side_effect=[r1, r2]) as mock_post:
        events = _call_ollama_extract(long_doc, "Denver Minutes", ["Alice Smith"])

    assert mock_post.call_count == 2
    assert [e["title"] for e in events] == ["Ordinance No. 10", "Ordinance No. 20"]


def test_find_event_context_snippet_locates_deep_ordinance() -> None:
    filler = "Routine procedural notes and attendance log. " * 300
    target = "ORDINANCE NO. 173, 2026: Passed 7-0. Ayes: Stout, Kennedy, Nguyen."
    full_text = filler + "\n\n" + target + "\n\n" + filler
    snippet = find_event_context_snippet(full_text, "Second Reading of Ordinance No. 173, 2026", window_chars=1200)
    assert "ORDINANCE NO. 173, 2026" in snippet
    assert "Passed 7-0" in snippet


def test_evaluate_repaired_vote_blocks_ungrounded_and_contradictions() -> None:
    entities = [
        {"ocd_person_id": "p1", "name": "Anna Stout", "active": 1},
        {"ocd_person_id": "p2", "name": "Cody Kennedy", "active": 1},
    ]
    snippet = "Ordinance 14 passed 2-0. Ayes: Stout, Kennedy."

    # Ungrounded voter rejected
    ok_u, _, reason_u = evaluate_repaired_vote(
        {
            "found_in_excerpt": True,
            "outcome": "Passed",
            "yes_count": 2,
            "no_count": 0,
            "abstain_count": 0,
            "absent_count": 0,
            "votes": [{"name": "Jane Phantom", "vote": "Yes"}],
        },
        snippet=snippet,
        active_entities=entities,
    )
    assert not ok_u and "unmatched_roster_voter" in reason_u

    # Still contradictory tally rejected
    ok_c, _, reason_c = evaluate_repaired_vote(
        {
            "found_in_excerpt": True,
            "outcome": "Passed",
            "yes_count": 1,
            "no_count": 0,
            "abstain_count": 0,
            "absent_count": 0,
            "votes": [{"name": "Anna Stout", "vote": "Yes"}, {"name": "Cody Kennedy", "vote": "Yes"}],
        },
        snippet=snippet,
        active_entities=entities,
    )
    assert not ok_c and "repaired_votes_still_exceed_tally" in reason_c

    # Valid grounded reconciliation passes
    ok_g, cleaned, _ = evaluate_repaired_vote(
        {
            "found_in_excerpt": True,
            "outcome": "Passed",
            "yes_count": 2,
            "no_count": 0,
            "abstain_count": 0,
            "absent_count": 0,
            "votes": [{"name": "Anna Stout", "vote": "Yes"}, {"name": "Cody Kennedy", "vote": "Yes"}],
            "reason": "Corrected header yes_count from 1 to 2 to match roll call.",
        },
        snippet=snippet,
        active_entities=entities,
    )
    assert ok_g and cleaned["yes_count"] == 2 and len(cleaned["votes"]) == 2


def test_repair_needs_review_events_end_to_end(tmp_path: Path) -> None:
    db = tmp_path / "repair.db"
    conn = sqlite3.connect(str(db))
    conn.executescript(
        """
        CREATE TABLE documents (doc_id INTEGER PRIMARY KEY, raw_text TEXT);
        CREATE TABLE entities (ocd_person_id TEXT PRIMARY KEY, jurisdiction_id TEXT, name TEXT, active INTEGER DEFAULT 1);
        CREATE TABLE events (
            event_id TEXT PRIMARY KEY,
            jurisdiction_id TEXT,
            doc_id INTEGER,
            meeting_date TEXT,
            title TEXT,
            event_type TEXT,
            outcome TEXT,
            yes_count INTEGER,
            no_count INTEGER,
            abstain_count INTEGER,
            absent_count INTEGER,
            vote_margin INTEGER,
            impact_score REAL,
            qa_status TEXT,
            qa_notes TEXT
        );
        CREATE TABLE entity_actions (
            action_id INTEGER PRIMARY KEY AUTOINCREMENT,
            event_id TEXT,
            entity_id TEXT,
            action_type TEXT,
            value TEXT,
            is_pivotal INTEGER DEFAULT 0
        );
        INSERT INTO documents VALUES (1, 'Ordinance No. 14 passed 2-0. Ayes: Anna Stout, Cody Kennedy.');
        INSERT INTO entities VALUES
            ('p1', 'ocd-division/country:us/state:co/place:gj', 'Anna Stout', 1),
            ('p2', 'ocd-division/country:us/state:co/place:gj', 'Cody Kennedy', 1);
        INSERT INTO events VALUES
            ('ev1', 'ocd-division/country:us/state:co/place:gj', 1, '2026-12-01',
             'Ordinance No. 14', 'ordinance', 'Passed', 1, 0, 0, 0, 1, 50.0, 'needs_review', 'named_votes_exceed_tally');
        INSERT INTO entity_actions (event_id, entity_id, action_type, value) VALUES
            ('ev1', 'p1', 'vote', 'Yes'),
            ('ev1', 'p2', 'vote', 'Yes');
        """
    )
    conn.commit()
    conn.close()

    def fake_judge(_prompt: str, _model: str) -> str:
        return json.dumps({
            "found_in_excerpt": True,
            "outcome": "Passed",
            "yes_count": 2,
            "no_count": 0,
            "abstain_count": 0,
            "absent_count": 0,
            "votes": [
                {"name": "Anna Stout", "vote": "Yes"},
                {"name": "Cody Kennedy", "vote": "Yes"},
            ],
            "reason": "Roll call shows 2 Ayes (Stout, Kennedy), not 1.",
        })

    res = repair_needs_review_events(db, limit=5, dry_run=False, llm_fn=fake_judge)
    assert res["inspected"] == 1
    assert res["repaired"] == 1
    assert res["rejected_by_eval"] == 0

    conn = sqlite3.connect(str(db))
    row = conn.execute("SELECT yes_count, qa_status, qa_notes FROM events WHERE event_id='ev1'").fetchone()
    votes = conn.execute("SELECT entity_id, value FROM entity_actions WHERE event_id='ev1' ORDER BY entity_id").fetchall()
    conn.close()
    assert row[0] == 2
    assert row[1] == "verified"
    assert "repaired_by_judge" in row[2]
    assert votes == [("p1", "Yes"), ("p2", "Yes")]
