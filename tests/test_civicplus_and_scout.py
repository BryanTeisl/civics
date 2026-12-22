"""Unit tests for CivicPlusAdapter ViewFile parsing and Unicode/multi-word scout slugification."""
from __future__ import annotations

from unittest.mock import MagicMock, patch

from civicpulse.adapters.civicplus import CivicPlusAdapter
from civicpulse.agents.scout import build_ocd_id, candidate_slugs, slugify_place
from civicpulse.agents.swarm_handlers import build_ocd_division_id


def test_scout_slugify_handles_unicode_diacritics_and_city_in_place_name():
    assert slugify_place("Cañon City City Council") == "canon_city"
    assert build_ocd_id("Cañon City City Council", "CO", "city") == "ocd-division/country:us/state:co/place:canon_city"
    assert build_ocd_division_id("Cañon City City Council", "CO", "city") == "ocd-division/country:us/state:co/place:canon_city"
    assert slugify_place("Commerce City City Council") == "commerce_city"
    assert slugify_place("Fort Collins City Council") == "fort_collins"
    assert slugify_place("San José City Council") == "san_jose"

    slugs = candidate_slugs("Cañon City City Council", "CO")
    assert "canoncity" in slugs
    assert "canoncityco" in slugs
    assert "canon" in slugs


def test_civicplus_adapter_skips_nav_links_and_parses_viewfile_dates():
    sample_html = """
    <html><body>
      <a href="#contentarea">Skip to Main Content</a>
      <a href="/AgendaCenter/City-Council-2/">Agenda Center</a>
      <a href="/rss.aspx#agendaCenter">RSS</a>
      <a href="/list.aspx#agendaCenter">Notify Me</a>
      <a href="/AgendaCenter/ViewFile/Agenda/_12212026-1282" aria-label="December 21, 2026, City Council Special Meeting Agenda (PDF). View Agenda">City Council Special Meeting Agenda (PDF)</a>
      <a href="/AgendaCenter/ViewFile/Agenda/_12212026-1282" aria-label="December 21, 2026, City Council Special Meeting Agenda (PDF). View Agenda">Agenda</a>
      <a href="/AgendaCenter/ViewFile/Minutes/_11162026-1267" aria-label="November 16, 2026, City Council Regular Meeting Minutes (PDF). View Minutes">Minutes</a>
    </body></html>
    """
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.text = sample_html
    mock_resp.raise_for_status = MagicMock()

    adapter = CivicPlusAdapter()
    with patch("civicpulse.adapters.civicplus.requests.get", return_value=mock_resp):
        docs = adapter.fetch_documents(
            "ocd-division/country:us/state:co/place:canon_city",
            "https://www.canoncity.org/AgendaCenter/City-Council-2/",
            2026,
            limit=10,
        )

    assert len(docs) == 2
    assert docs[0].meeting_date == "2026-12-21"
    assert docs[0].doc_type == "agenda"
    assert "Special Meeting Agenda" in docs[0].title
    assert docs[1].meeting_date == "2026-11-16"
    assert docs[1].doc_type == "minutes"
    assert "November 16, 2026" in docs[1].title
