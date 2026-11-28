"""Offline unit tests for CivicPulse Personalized Email Digest Generator."""
from __future__ import annotations

import datetime as dt
import json
import sqlite3
from pathlib import Path

from civicpulse.pipeline.send_email_digest import load_digest_data, render_subscriber_digest


def test_personalized_digest_filters_strictly_by_subscribed_jurisdictions(tmp_path: Path):
    db = tmp_path / "test_email.db"
    pub = tmp_path / "public"
    (pub / "data").mkdir(parents=True)

    today = dt.date.today()
    recent = (today - dt.timedelta(days=2)).isoformat()
    upcoming = (today + dt.timedelta(days=3)).isoformat()

    conn = sqlite3.connect(db)
    conn.executescript(f"""
        CREATE TABLE jurisdictions (ocd_division_id TEXT PRIMARY KEY, name TEXT);
        CREATE TABLE events (
            event_id TEXT PRIMARY KEY,
            jurisdiction_id TEXT,
            meeting_date TEXT,
            title TEXT,
            topic TEXT,
            outcome TEXT,
            impact_score REAL,
            plain_summary TEXT,
            source_url TEXT,
            is_procedural INTEGER DEFAULT 0
        );
        INSERT INTO jurisdictions VALUES
            ('ocd-division/country:us/state:co/place:fort_collins', 'Fort Collins City Council'),
            ('ocd-division/country:us/state:co/place:denver', 'Denver City Council');
        INSERT INTO events VALUES
            ('ev-fc-1', 'ocd-division/country:us/state:co/place:fort_collins', '{recent}', 'Ordinance Adopting Transit Housing Code', 'Housing & Development', 'Passed 5-2', 84.0, 'Allows multi-family housing near bus routes.', 'https://fcgov.com/1', 0),
            ('ev-fc-proc', 'ocd-division/country:us/state:co/place:fort_collins', '{recent}', 'Motion to go into Executive Session', 'General', 'Passed', 12.0, '', '', 1),
            ('ev-den-1', 'ocd-division/country:us/state:co/place:denver', '{recent}', 'Denver Airport Concourse Expansion', 'Budget & Finance', 'Passed 11-2', 90.0, 'Funds new gates at DIA.', 'https://denver.legistar.com/1', 0);
    """)
    conn.commit()
    conn.close()

    (pub / "data" / "agenda_previews.json").write_text(
        json.dumps([
            {
                "jurisdiction_id": "ocd-division/country:us/state:co/place:fort_collins",
                "jurisdiction_name": "Fort Collins City Council",
                "meeting_date": upcoming,
                "meeting_title": "Regular City Council Meeting",
                "source_url": "https://fortcollins.portal.civicclerk.com/",
                "items": [{"title": "Second Reading: Water Utility Rate Update"}],
            },
            {
                "jurisdiction_id": "ocd-division/country:us/state:co/place:denver",
                "jurisdiction_name": "Denver City Council",
                "meeting_date": upcoming,
                "meeting_title": "Denver Regular Session",
                "source_url": "https://denver.legistar.com/",
                "items": [],
            },
        ]),
        encoding="utf-8",
    )

    data = load_digest_data(db_path=db, public_dir=pub)
    msg = render_subscriber_digest(
        {
            "email": "resident@example.com",
            "jurisdiction_ids": ["ocd-division/country:us/state:co/place:fort_collins"],
            "unsubscribe_token": "tok-abc-123",
        },
        data,
        site_url="https://civics-d03.pages.dev",
    )

    assert msg is not None
    assert "Fort Collins City Council" in msg["subject"]
    assert "Transit Housing Code" in msg["html"]
    assert "Water Utility Rate Update" in msg["html"]
    assert "Denver Airport" not in msg["html"]
    assert "Executive Session" not in msg["html"]
    assert "https://civics-d03.pages.dev/api/unsubscribe?token=tok-abc-123" in msg["html"]
    assert msg["unsubscribe_url"] == "https://civics-d03.pages.dev/api/unsubscribe?token=tok-abc-123"
