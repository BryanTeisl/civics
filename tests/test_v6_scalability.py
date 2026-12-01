"""Offline unit tests for CivicPulse v6 Scalability & Link Resilience."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from civicpulse.adapters.diligent import (
    DiligentAdapter,
    build_meeting_permalink,
    parse_diligent_date,
    parse_meetings_json,
    parse_portal_html_fallback,
)
from civicpulse.pipeline.link_health import (
    canonicalize_url,
    ensure_health_schema,
    record_adapter_outcome,
    sanitize_public_exports,
    should_skip_circuit_breaker,
)
from civicpulse.pipeline.sync_config import sync_declarative_config
from civicpulse.pipeline.sync_council_districts import select_best_layer_ids


def test_canonicalize_url_rewrites_ephemeral_and_raw_vendor_links():
    assert (
        canonicalize_url(
            "https://fortcollinsco.api.civicclerk.com/v1/Events/1234",
            portal_url="https://fortcollinsco.portal.civicclerk.com/",
            adapter_type="civicclerk",
        )
        == "https://fortcollinsco.portal.civicclerk.com/event/1234/files"
    )
    assert (
        canonicalize_url(
            "https://ccprod.blob.core.windows.net/files/doc.pdf?sv=2020-08-04&se=2026-10-27&sig=abc",
            portal_url="https://fortcollinsco.portal.civicclerk.com/",
            adapter_type="civicclerk",
        )
        == "https://fortcollinsco.portal.civicclerk.com/"
    )
    assert (
        canonicalize_url(
            "https://webapi.legistar.com/v1/denver/matters/98765",
            portal_url="https://denver.legistar.com/Calendar.aspx",
            adapter_type="legistar",
        )
        == "https://denver.legistar.com/LegislationDetail.aspx?ID=98765"
    )
    assert (
        canonicalize_url(
            "https://pub-bouldercounty.escribemeetings.com/FileStream.ashx?DocumentId=99",
            portal_url="https://pub-bouldercounty.escribemeetings.com/",
            adapter_type="escribe",
        )
        == "https://pub-bouldercounty.escribemeetings.com/"
    )
    assert (
        canonicalize_url(
            "https://psdschools.community.diligentoneplatform.com/Services/MeetingsService.svc/meetings?id=412",
            portal_url="https://psdschools.community.diligentoneplatform.com/Portal/",
            adapter_type="diligent",
        )
        == "https://psdschools.community.diligentoneplatform.com/Portal/MeetingInformation.aspx?Org=Cal&Id=412"
    )
    assert canonicalize_url("https://council.city.gov/agenda", portal_url="https://example.org") == ""


def test_circuit_breaker_degrades_on_3_failures_and_recovers(tmp_path: Path):
    db = tmp_path / "cb.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE jurisdictions (ocd_division_id TEXT PRIMARY KEY, name TEXT, status TEXT, adapter_type TEXT, portal_url TEXT)")
    conn.execute("INSERT INTO jurisdictions VALUES ('j1', 'Test City', 'active', 'civicclerk', 'https://test.portal.civicclerk.com/')")
    conn.commit()
    ensure_health_schema(conn)

    assert not should_skip_circuit_breaker(conn, "j1")
    record_adapter_outcome(conn, "j1", False, "timeout", failure_threshold=3)
    record_adapter_outcome(conn, "j1", False, "timeout", failure_threshold=3)
    assert not should_skip_circuit_breaker(conn, "j1")

    res = record_adapter_outcome(conn, "j1", False, "http_404", http_status=404, failure_threshold=3)
    assert res["health_status"] == "portal_changed"
    assert should_skip_circuit_breaker(conn, "j1")

    rec = record_adapter_outcome(conn, "j1", True)
    assert rec["health_status"] == "healthy"
    assert rec["consecutive_failures"] == 0
    assert not should_skip_circuit_breaker(conn, "j1")
    conn.close()


def test_diligent_adapter_parses_wcf_iso_html_and_dedupes_db(tmp_path: Path):
    assert parse_diligent_date("/Date(1760400000000)/") == "2025-10-14"
    assert parse_diligent_date("2026-12-08T18:00:00Z") == "2026-12-08"

    host = "psdschools.community.diligentoneplatform.com"
    raw_payload = {
        "d": [
            {"Id": 501, "Title": "Regular Board Meeting", "Date": "/Date(1796688000000)/", "HasMinutes": False},
            {"Id": 499, "Title": "Work Session", "Date": "2026-11-10T17:30:00", "HasMinutes": True},
        ]
    }
    parsed = parse_meetings_json(raw_payload, host)
    assert len(parsed) == 2
    assert parsed[0]["permalink"] == build_meeting_permalink(host, 501)
    assert parsed[1]["has_minutes"] is True

    html_sample = '<div>Nov 12, 2026 <a href="/Portal/MeetingInformation.aspx?Org=Cal&Id=612">Business Meeting</a></div>'
    html_parsed = parse_portal_html_fallback(html_sample, host)
    assert len(html_parsed) == 1 and html_parsed[0]["meeting_date"] == "2026-11-12"

    db = tmp_path / "dil.db"
    conn = sqlite3.connect(db)
    conn.executescript("""
        CREATE TABLE jurisdictions (ocd_division_id TEXT PRIMARY KEY, name TEXT, status TEXT, adapter_type TEXT, portal_url TEXT);
        CREATE TABLE documents (doc_id INTEGER PRIMARY KEY AUTOINCREMENT, jurisdiction_id TEXT, doc_type TEXT, title TEXT, meeting_date TEXT, source_url TEXT, raw_text TEXT, status TEXT, content_hash TEXT);
        INSERT INTO jurisdictions VALUES ('psd', 'Poudre School District', 'active', 'diligent', 'https://psdschools.community.diligentoneplatform.com/Portal/');
    """)
    conn.commit()

    ad = DiligentAdapter()
    ad.fetch_meetings = lambda **kwargs: parsed  # type: ignore[method-assign]
    ad.fetch_meeting_text = lambda url: "Board meeting roll call text " * 30  # type: ignore[method-assign]

    r1 = ad.sync_jurisdiction_to_db(conn, "psd", "https://psdschools.community.diligentoneplatform.com/Portal/", "psdschools")
    r2 = ad.sync_jurisdiction_to_db(conn, "psd", "https://psdschools.community.diligentoneplatform.com/Portal/", "psdschools")
    assert r1["documents_inserted"] == 2
    assert r2["documents_inserted"] == 0
    conn.close()


def test_dynamic_gis_layer_discovery_ignores_hardcoded_indices():
    fake_service_meta = {
        "layers": [
            {"id": 0, "name": "City Limits", "geometryType": "esriGeometryPolygon"},
            {"id": 5, "name": "Council Ward Labels", "geometryType": "esriGeometryPoint"},
            {"id": 14, "name": "City Council Wards", "geometryType": "esriGeometryPolygon"},
            {"id": 22, "name": "Fire Hydrants", "geometryType": "esriGeometryPoint"},
        ]
    }
    ids = select_best_layer_ids(fake_service_meta, ["ward", "council"])
    assert ids[0] == 14


def test_declarative_sync_upgrades_poudre_to_diligent_and_sanitizes_dead_exports(tmp_path: Path):
    db = tmp_path / "sync.db"
    pub = tmp_path / "public"
    (pub / "data").mkdir(parents=True)

    conn = sqlite3.connect(db)
    conn.executescript("""
        CREATE TABLE jurisdictions (ocd_division_id TEXT PRIMARY KEY, name TEXT, level TEXT, status TEXT, adapter_type TEXT, portal_url TEXT);
        CREATE TABLE entities (ocd_person_id TEXT PRIMARY KEY, jurisdiction_id TEXT, name TEXT, entity_type TEXT, role TEXT, district TEXT, email TEXT, website_url TEXT, active INTEGER);
        CREATE TABLE documents (doc_id INTEGER PRIMARY KEY AUTOINCREMENT, jurisdiction_id TEXT, doc_type TEXT, source_url TEXT, meeting_date TEXT, status TEXT);
        INSERT INTO jurisdictions VALUES ('ocd-division/country:us/state:co/school_district:poudre_r1', 'Poudre School District Board of Education', 'school_district', 'active', 'gov_web', 'https://www.psdschools.org/board-of-education');
        INSERT INTO documents (jurisdiction_id, doc_type, source_url, meeting_date, status) VALUES ('ocd-division/country:us/state:co/school_district:poudre_r1', 'agenda', 'https://old-dead.psdschools.org/broken.pdf', '2026-11-01', 'indexed');
    """)
    conn.commit()
    conn.close()

    cfg_root = Path(__file__).resolve().parents[1] / "config"
    res = sync_declarative_config(
        db_path=db,
        jurisdictions_cfg_path=cfg_root / "jurisdictions.json",
        rosters_cfg_path=cfg_root / "rosters" / "verified_overrides.json",
        apply_rosters=True,
    )
    assert res["jurisdictions_synced"] == 1
    assert res["rosters_upserted"] == 7
    assert any("gov_web -> diligent" in u for u in res["adapter_upgrades"])

    conn = sqlite3.connect(db)
    conn.execute("UPDATE documents SET url_status = 'dead' WHERE source_url LIKE '%broken.pdf'")
    conn.commit()
    conn.close()

    (pub / "data" / "upcoming_meetings.json").write_text(
        json.dumps({"meetings": [{"jurisdiction_id": "ocd-division/country:us/state:co/school_district:poudre_r1", "source_url": "https://old-dead.psdschools.org/broken.pdf"}]}),
        encoding="utf-8",
    )
    rep = sanitize_public_exports(db, pub)
    assert rep["links_rewritten_to_durable"] == 1
    fixed = json.loads((pub / "data" / "upcoming_meetings.json").read_text(encoding="utf-8"))
    assert fixed["meetings"][0]["source_url"] == "https://psdschools.community.diligentoneplatform.com/Portal/"
