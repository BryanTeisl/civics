from unittest.mock import patch

from civicpulse.db import get_connection
from civicpulse.pipeline.worker import _extract_html_text, _is_pivotal_vote, _match_entity_id, run_worker


def test_html_text_extractor_strips_scripts_and_nav():
    html = "<html><head><style>body{}</style></head><body><nav>Menu</nav><main><h1>Ordinance 12</h1><p>Passed 6-1.</p></main><script>alert(1)</script></body></html>"
    text = _extract_html_text(html)
    assert "Ordinance 12" in text
    assert "Passed 6-1." in text
    assert "alert(1)" not in text
    assert "Menu" not in text


def test_entity_matching_and_pivotal_vote_logic():
    roster = [
        {"ocd_person_id": "ocd-person/fc_1", "name": "Emily Francis"},
        {"ocd_person_id": "ocd-person/fc_2", "name": "Chris Conway"},
    ]
    assert _match_entity_id("Emily Francis", roster) == "ocd-person/fc_1"
    assert _match_entity_id("Councilmember Conway", roster) == "ocd-person/fc_2"
    assert _match_entity_id("Unknown Person", roster) is None

    assert _is_pivotal_vote("Yes", "Passed", 4, 3) == 1
    assert _is_pivotal_vote("Yes", "Passed", 7, 0) == 0
    assert _is_pivotal_vote("No", "Failed", 3, 4) == 1


def test_worker_fetches_text_and_inserts_events_and_votes(sample_db):
    conn = get_connection(sample_db)
    conn.execute(
        """
        INSERT INTO documents (jurisdiction_id, external_id, meeting_date, doc_type, title, source_url, content_hash, status)
        VALUES ('ocd-division/country:us/state:co/place:fort_collins', 'min_200', '2026-11-20', 'minutes',
                'Regular Council Minutes', 'https://example.org/minutes.html', 'hash_200', 'pending')
        """
    )
    conn.commit()
    conn.close()

    fake_text = "Regular Meeting Minutes. Ordinance No. 055 regarding transit funding passed 4-3. Emily Francis voted Yes. Chris Conway voted No." * 3
    fake_events = [
        {
            "title": "Ordinance No. 055: Transit Funding",
            "event_type": "ordinance",
            "topic": "Transit",
            "outcome": "Passed",
            "yes_count": 4,
            "no_count": 3,
            "abstain_count": 0,
            "absent_count": 0,
            "plain_summary": "Funds expanded local bus service.",
            "diff_summary": "Adds $2M to transit operations.",
            "votes": [
                {"name": "Emily Francis", "vote": "Yes", "rationale_summary": "Supports transit", "verbatim_quote": ""},
                {"name": "Conway", "vote": "No", "rationale_summary": "Cost concerns", "verbatim_quote": ""},
            ],
        }
    ]

    with patch("civicpulse.pipeline.worker.fetch_document_text", return_value=fake_text), patch(
        "civicpulse.pipeline.worker._call_ollama_extract", return_value=fake_events
    ):
        stats = run_worker(db_path=sample_db, limit=5)

    assert stats["fetched"] == 1
    assert stats["processed"] == 1
    assert stats["events_created"] == 1
    assert stats["votes_created"] == 2

def test_primegov_compiled_document_pdf_resolver():
    from unittest.mock import MagicMock, patch
    from civicpulse.pipeline.worker import fetch_document_text

    fake_resp = MagicMock()
    fake_resp.ok = True
    fake_resp.headers = {"Content-Type": "application/pdf"}
    fake_resp.content = b"%PDF-1.4 fake pdf bytes"

    url = "https://longmont.primegov.com/Portal/Meeting?meetingTemplateId=17512"
    with patch("civicpulse.pipeline.worker.requests.get", return_value=fake_resp) as mock_get, patch(
        "civicpulse.pipeline.worker._extract_pdf_text", return_value="Longmont City Council Minutes Passed 7-0."
    ) as mock_pdf:
        text = fetch_document_text(url, doc_type="minutes")

    mock_get.assert_called_once()
    assert mock_get.call_args[0][0] == "https://longmont.primegov.com/Public/CompiledDocument/17512"
    mock_pdf.assert_called_once_with(b"%PDF-1.4 fake pdf bytes")
    assert "Longmont City Council Minutes" in text


def test_fetch_document_text_retries_with_browser_headers_on_403():
    from unittest.mock import MagicMock, patch
    from civicpulse.pipeline.worker import fetch_document_text

    blocked = MagicMock()
    blocked.status_code = 403

    ok_resp = MagicMock()
    ok_resp.status_code = 200
    ok_resp.headers = {"Content-Type": "application/pdf"}
    ok_resp.content = b"%PDF-1.4 denver minutes"
    ok_resp.raise_for_status = MagicMock()

    url = "https://denver.legistar1.com/denver/meetings/2026/12/13094_M_City_Council_26-12-07_Council_Minutes.pdf"
    with patch("civicpulse.pipeline.worker.requests.get", side_effect=[blocked, ok_resp]) as mock_get, patch(
        "civicpulse.pipeline.worker._extract_pdf_text", return_value="Denver City Council Minutes"
    ):
        text = fetch_document_text(url, doc_type="minutes")

    assert mock_get.call_count == 2
    retry_headers = mock_get.call_args_list[1].kwargs["headers"]
    assert "Chrome/" in retry_headers["User-Agent"]
    assert retry_headers["Referer"] == "https://denver.legistar1.com/"
    assert "Denver City Council Minutes" in text


def test_worker_auto_syncs_empty_roster_before_extraction(sample_db):
    """Newly onboarded jurisdictions with 0 active entities should auto-sync their roster before vote matching."""
    jid = "ocd-division/country:us/state:co/place:craig"
    conn = get_connection(sample_db)
    conn.execute(
        """
        INSERT OR IGNORE INTO jurisdictions (ocd_division_id, name, level, adapter_type, portal_url, status)
        VALUES (?, 'Craig City Council', 'city', 'civicclerk', 'https://craigco.portal.civicclerk.com/', 'active')
        """,
        (jid,),
    )
    conn.execute(
        """
        INSERT INTO documents (jurisdiction_id, external_id, meeting_date, doc_type, title, source_url, content_hash, status)
        VALUES (?, 'craig_min_1', '2026-11-24', 'minutes',
                'City Council Minutes', 'https://example.org/craig.pdf', 'hash_craig_1', 'pending')
        """,
        (jid,),
    )
    conn.commit()
    conn.close()

    def _fake_sync_rosters(db_path=None, jurisdiction_id=None, force=False, **kwargs):
        c = get_connection(db_path)
        c.execute(
            """
            INSERT OR IGNORE INTO entities (ocd_person_id, jurisdiction_id, name, entity_type, role, active)
            VALUES ('ocd-person/co-craig-chris-nichols', ?, 'Chris Nichols', 'legislator', 'Mayor', 1)
            """,
            (jurisdiction_id,),
        )
        c.commit()
        c.close()
        return {"synced": 1, "added": 1}

    fake_text = "Craig City Council Regular Meeting Minutes. Mayor Chris Nichols present. Ordinance 1142 passed 7-0." * 3
    fake_events = [
        {
            "title": "Ordinance 1142: Water Rates",
            "event_type": "ordinance",
            "topic": "Utilities & Water",
            "outcome": "Passed",
            "yes_count": 1,
            "no_count": 0,
            "abstain_count": 0,
            "absent_count": 0,
            "plain_summary": "Updates municipal water rates.",
            "diff_summary": "Adjusts water rate schedule.",
            "votes": [
                {"name": "Chris Nichols", "vote": "Yes", "rationale_summary": "Supports rate update", "verbatim_quote": ""}
            ],
        }
    ]

    with patch("civicpulse.pipeline.worker.fetch_document_text", return_value=fake_text), patch(
        "civicpulse.pipeline.roster_sync.sync_rosters", side_effect=_fake_sync_rosters
    ) as mock_sync, patch(
        "civicpulse.pipeline.worker._call_ollama_extract", return_value=fake_events
    ) as mock_extract:
        stats = run_worker(db_path=sample_db, jurisdiction_id=jid, limit=2)

    mock_sync.assert_called_once_with(db_path=sample_db, jurisdiction_id=jid, force=True)
    assert mock_extract.call_args.kwargs["roster_names"] == ["Chris Nichols"]
    assert stats["events_created"] == 1
    assert stats["votes_created"] == 1
