"""Repeatable CI contract tests guarding P0/P1 frontend, edge API, and export regressions."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from civicpulse.pipeline.export_enhancements import run_export_enhancements
from scripts.validate_exports import validate_data_dir

REPO_ROOT = Path(__file__).resolve().parent.parent
APP_JS = (REPO_ROOT / "public" / "js" / "civicpulse_app.js").read_text(encoding="utf-8")
EMBED_HTML = (REPO_ROOT / "public" / "embed.html").read_text(encoding="utf-8")
GEOCODE_FN = REPO_ROOT / "functions" / "api" / "geocode.js"
CO_ALIASES = json.loads((REPO_ROOT / "config" / "jurisdictions" / "colorado_major_groups.json").read_text(encoding="utf-8"))


def test_p0_boot_unclaimed_directory_is_null_guarded():
    assert 'const badgeEl = document.getElementById("unclaimedTotalBadge");' in APP_JS
    assert "if (!badgeEl || !grid) return;" in APP_JS


def test_p0_address_lookup_uses_edge_proxy_not_direct_census_cors():
    assert GEOCODE_FN.exists(), "Cloudflare Pages Function functions/api/geocode.js must exist"
    assert "/api/geocode?address=" in APP_JS
    assert "geocoding.geo.census.gov" not in APP_JS, "Browser must not call Census Geocoder directly (CORS blocked)"


def test_p1_alignment_and_contacts_contracts_match_exports():
    assert 'fetchJsonSafe("data/alignment_explorer.json"' in APP_JS
    assert "alignment_matrix.json" not in APP_JS
    assert "a.split_events" in APP_JS
    assert "p.rep_a" in APP_JS and "p.rep_b" in APP_JS
    assert "contactsRaw?.by_jurisdiction" in APP_JS
    assert "council_comment_email" in APP_JS


def test_p1_votes_search_preserves_input_focus_via_separate_list_container():
    assert 'id="wsVotesList"' in APP_JS
    assert 'renderCardsInto(listEl, exportBtn)' in APP_JS


def test_p1_embed_supports_digest_and_ocd_division_ids():
    assert 'embedType === "digest"' in EMBED_HTML
    assert "executive_digest.json" in EMBED_HTML
    assert 'replace(/[^a-z0-9_:/-]/gi, "")' in EMBED_HTML


def test_p1_global_search_has_reps_index_and_clean_glyphs():
    assert "AppState.repsIndex" in APP_JS
    assert "quotes_text" in APP_JS
    assert " ? ${" not in APP_JS
    assert "Profile ?" not in APP_JS
    assert "for ?${esc(" not in APP_JS


def test_p1_bvsd_census_alias_is_configured():
    aliases = {k.lower(): v for k, v in (CO_ALIASES.get("aliases_by_census_name") or {}).items()}
    assert aliases["boulder valley school district re-2"]["ocd_division_id"] == (
        "ocd-division/country:us/state:co/school_district:boulder_valley_re2"
    )


def test_p1_export_enhancements_emits_reps_index_quotes_and_filters_bad_dates(tmp_path: Path):
    db = tmp_path / "test.db"
    pub = tmp_path / "public"
    data = pub / "data"
    data.mkdir(parents=True)

    conn = sqlite3.connect(db)
    conn.executescript("""
        CREATE TABLE jurisdictions (
            ocd_division_id TEXT PRIMARY KEY, name TEXT, level TEXT,
            adapter_type TEXT, portal_url TEXT, status TEXT
        );
        CREATE TABLE entities (
            ocd_person_id TEXT PRIMARY KEY, jurisdiction_id TEXT, name TEXT,
            role TEXT, district TEXT, active INTEGER DEFAULT 1
        );
        CREATE TABLE documents (
            doc_id INTEGER PRIMARY KEY, jurisdiction_id TEXT, meeting_date TEXT,
            doc_type TEXT, title TEXT, source_url TEXT
        );
        CREATE TABLE events (
            event_id TEXT PRIMARY KEY, jurisdiction_id TEXT, doc_id INTEGER,
            meeting_date TEXT, title TEXT, event_type TEXT, topic TEXT,
            outcome TEXT, yes_count INTEGER, no_count INTEGER, abstain_count INTEGER,
            plain_summary TEXT, source_url TEXT, qa_status TEXT
        );
        CREATE TABLE entity_actions (event_id TEXT, entity_id TEXT, value TEXT, quote TEXT);

        INSERT INTO jurisdictions VALUES
            ('ocd-division/country:us/state:co/place:fort_collins', 'Fort Collins City Council', 'city', 'civicclerk', 'https://fortcollinsco.portal.civicclerk.com/', 'active');
        INSERT INTO entities VALUES
            ('p1', 'ocd-division/country:us/state:co/place:fort_collins', 'Emily Francis', 'Mayor Pro Tem', 'District 6', 1);
        INSERT INTO documents VALUES
            (1, 'ocd-division/country:us/state:co/place:fort_collins', 'https://bad.url/stream', 'minutes', '2026-10-27', 'minutes'),
            (2, 'ocd-division/country:us/state:co/place:fort_collins', '2027-01-15', 'agenda', 'Regular Council Meeting', 'https://fortcollinsco.portal.civicclerk.com/');
        INSERT INTO events VALUES
            ('ev1', 'ocd-division/country:us/state:co/place:fort_collins', 2, '2026-11-10',
             'Land Use Code Update', 'ordinance', 'Housing & Development', 'Passed', 6, 1, 0,
             'Updates housing density.', 'https://fcgov.com/1', 'verified');
        INSERT INTO entity_actions VALUES ('ev1', 'p1', 'Yes', 'Transit-oriented housing matters.');
    """)
    conn.commit()
    conn.close()

    (data / "directory.json").write_text(
        json.dumps({"jurisdictions": [{"ocd_division_id": "ocd-division/country:us/state:co/place:fort_collins", "level": "city", "status": "active"}]}),
        encoding="utf-8",
    )

    run_export_enhancements(str(db), pub)

    directory = json.loads((data / "directory.json").read_text(encoding="utf-8"))
    assert len(directory.get("reps_index", [])) == 1
    assert directory["reps_index"][0]["name"] == "Emily Francis"

    search_idx = json.loads((data / "search_index.json").read_text(encoding="utf-8"))
    assert "Transit-oriented housing" in search_idx[0]["quotes_text"]

    upcoming = json.loads((data / "upcoming_meetings.json").read_text(encoding="utf-8"))
    assert len(upcoming["meetings"]) == 1
    assert upcoming["meetings"][0]["meeting_date"] == "2027-01-15"

    # Validator passes on clean upcoming_meetings.json and fails on malformed date
    assert validate_data_dir(data) == []
    (data / "upcoming_meetings.json").write_text(
        json.dumps({"meetings": [{"meeting_date": "https://bad.url", "title": "Oops"}]}),
        encoding="utf-8",
    )
    errs = validate_data_dir(data)
    assert any("non-ISO meeting_date" in e for e in errs)


def test_p2_coverage_drawer_targets_workspace_section():
    drawer_js = (REPO_ROOT / "public" / "js" / "coverage_drawer.js").read_text(encoding="utf-8")
    assert 'document.getElementById("workspaceSection")' in drawer_js


def test_p2_mailto_preserves_commas_and_error_report_uses_data_fix_label():
    assert '.split(",")' in APP_JS and '.join(",")' in APP_JS
    assert 'labels: "data-fix"' in APP_JS
    assert 'jurId ? `- **OCD Division ID:** ${jurId}` : ""' in APP_JS


def test_p2_rss_engagement_guides_and_federal_co_are_wired():
    assert 'fetchJsonSafe("data/engagement_guides.json"' in APP_JS
    assert 'fetchJsonSafe("data/federal_co.json"' in APP_JS
    assert 'id="alertsRssSection"' in APP_JS
    assert 'window.renderEngageModal' in APP_JS
    assert 'AppState.federalCo' in APP_JS
    assert '.replace(/\\//g, "__")' in APP_JS


def test_p2_subscribe_endpoint_has_honeypot_and_rate_limiting():
    sub_js = (REPO_ROOT / "functions" / "api" / "subscribe.js").read_text(encoding="utf-8")
    assert "website_hp" in sub_js
    assert "subscribe_rate_log" in sub_js
    assert "TURNSTILE_SECRET_KEY" in sub_js
    assert "429" in sub_js


def test_journey_fixes_unicode_search_contact_guards_and_your_rep():
    assert 'normalize("NFKD")' in APP_JS
    assert "function cleanContactPhone(" in APP_JS
    assert "function cleanContactEmail(" in APP_JS
    assert "isCitywideMayor" in APP_JS
    assert "pro\\s*tem" in APP_JS
    assert "activeJurNames" in APP_JS
    assert "data-open-bill-card" in APP_JS
    assert "renderAlertsRss();" in APP_JS


def test_journey_fixes_exported_data_contracts():
    pub_dir = REPO_ROOT / "public"
    directory = json.loads((pub_dir / "data" / "directory.json").read_text(encoding="utf-8"))
    jurs = directory.get("jurisdictions", [])
    ids = {j.get("ocd_division_id") for j in jurs}
    assert "ocd-division/country:us/state:co/place:canon_city" in ids
    assert "ocd-division/country:us/state:co/place:ca_on" not in ids
    assert "ocd-division/country:us/state:co/place:ca_on_city" not in ids

    feeds_idx = json.loads((pub_dir / "data" / "feeds_index.json").read_text(encoding="utf-8"))
    assert "country_us__state_co__place_canon_city" in feeds_idx.get("jurisdictions", {})

    canon_shard = json.loads(
        (pub_dir / "data" / "country_us__state_co__place_canon_city.json").read_text(encoding="utf-8")
    )
    for ent in canon_shard.get("entities", []):
        assert str(ent.get("phone") or "").lower() != "not provided"
        assert str(ent.get("email") or "").lower() != "not provided"
        assert ent.get("name") != "Sarah McCulllar"
    mayors = [e for e in canon_shard.get("entities", []) if str(e.get("role") or "").strip().lower() == "mayor"]
    assert len(mayors) == 1

    west_shard = json.loads(
        (pub_dir / "data" / "country_us__state_co__place_westminster.json").read_text(encoding="utf-8")
    )
    rated = [
        e["metrics"]["attendance_rate"]
        for e in west_shard.get("entities", [])
        if (e.get("metrics") or {}).get("total_votes", 0) > 0
    ]
    assert rated and min(rated) >= 50


def test_polish_ux_and_nationwide_expansion_contracts():
    assert "requestUnmatchedLocBtn" in APP_JS
    assert "hasExplicitStateOrZip" in APP_JS
    assert "AppState.votesCommercialOnly = false;" in APP_JS
    assert "if ((ta > 0) !== (tb > 0)) return ta > 0 ? -1 : 1;" in APP_JS
    assert 'recentDoc.meeting_date ? ` (${esc(recentDoc.meeting_date)})` : ""' in APP_JS

    pub_dir = REPO_ROOT / "public"
    pueblo = json.loads(
        (pub_dir / "data" / "country_us__state_co__place_pueblo.json").read_text(encoding="utf-8")
    )
    pueblo_mayors = [e for e in pueblo.get("entities", []) if str(e.get("role") or "").strip().lower() == "mayor"]
    assert len(pueblo_mayors) == 1
    assert pueblo_mayors[0]["name"] == "Heather Graham"

    gj = json.loads(
        (pub_dir / "data" / "country_us__state_co__place_grand_junction.json").read_text(encoding="utf-8")
    )
    for ent in gj.get("entities", []):
        assert "(virtual)" not in str(ent.get("district") or "").lower()

    bvsd = json.loads(
        (pub_dir / "data" / "country_us__state_co__school_district_boulder_valley_re2.json").read_text(encoding="utf-8")
    )
    assert all("Laura Takmajian Shafer" != e.get("name") for e in bvsd.get("entities", []))

    digest = json.loads((pub_dir / "data" / "executive_digest.json").read_text(encoding="utf-8"))
    top_titles = [d.get("title") for d in digest.get("top_impact_decisions", [])[:5]]
    assert len(set(top_titles)) == len(top_titles)

    align = json.loads((pub_dir / "data" / "alignment_explorer.json").read_text(encoding="utf-8"))
    sterling_splits = (
        align.get("by_jurisdiction", {})
        .get("ocd-division/country:us/state:co/place:sterling", {})
        .get("recent_split_votes", [])
    )
    for sp in sterling_splits:
        assert not str(sp.get("title") or "").lower().startswith(("call to order", "invocation", "pledge of allegiance"))



