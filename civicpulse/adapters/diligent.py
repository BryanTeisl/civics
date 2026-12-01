"""Multi-Tenant Diligent Community / CivicWeb Adapter (civicpulse/adapters/diligent.py).

Scales across hundreds of U.S. school boards, cities, and special districts
hosted on `*.community.diligentoneplatform.com` or `*.civicweb.net` (including
Poudre School District R-1 at `https://psdschools.community.diligentoneplatform.com/Portal/`).

Uses the standard public JSON endpoint:
  https://{host}/Services/MeetingsService.svc/meetings

Always stores permanent human-readable permalinks:
  https://{host}/Portal/MeetingInformation.aspx?Org=Cal&Id={MeetingId}
"""
from __future__ import annotations

import argparse
import hashlib
import html as html_lib
import json
import re
import sqlite3
from datetime import date, datetime, timedelta, timezone
from html.parser import HTMLParser
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urljoin, urlparse

import requests

from civicpulse.pipeline.link_health import (
    ensure_health_schema,
    record_adapter_outcome,
    should_skip_circuit_breaker,
)

HDRS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/html;q=0.9, */*;q=0.8",
}


class _StdlibTextExtractor(HTMLParser):
    SKIP_TAGS = {"script", "style", "noscript", "nav", "footer"}

    def __init__(self) -> None:
        super().__init__()
        self._skip_depth = 0
        self._chunks: List[str] = []

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        if tag.lower() in self.SKIP_TAGS:
            self._skip_depth += 1

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() in self.SKIP_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1

    def handle_data(self, data: str) -> None:
        if self._skip_depth == 0:
            s = data.strip()
            if s:
                self._chunks.append(s)

    def get_text(self) -> str:
        return "\n".join(self._chunks)


def _html_to_clean_text(raw_html: str) -> str:
    parser = _StdlibTextExtractor()
    parser.feed(raw_html or "")
    return re.sub(r"\n{3,}", "\n\n", parser.get_text())[:60000]


def parse_diligent_date(raw_val: Any) -> Optional[str]:
    """Normalizes ISO dates, US dates, or Microsoft WCF `/Date(1730000000000)/` strings to YYYY-MM-DD."""
    if raw_val is None:
        return None
    s = str(raw_val).strip()
    if not s:
        return None

    m_wcf = re.search(r"/Date\((-?\d+)", s)
    if m_wcf:
        ms = int(m_wcf.group(1))
        dt = datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc)
        return dt.strftime("%Y-%m-%d")

    m_iso = re.match(r"(\d{4}-\d{2}-\d{2})", s)
    if m_iso:
        return m_iso.group(1)

    for fmt in ("%m/%d/%Y", "%B %d, %Y", "%b %d, %Y", "%Y/%m/%d"):
        try:
            return datetime.strptime(s[:25].split(" at ")[0].strip(), fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return None


def extract_host(portal_url: str, vendor_tenant: str = "") -> str:
    if portal_url:
        p = urlparse(portal_url)
        if p.netloc:
            return p.netloc
    if vendor_tenant:
        if "." in vendor_tenant:
            return vendor_tenant
        return f"{vendor_tenant}.community.diligentoneplatform.com"
    return ""


def build_meeting_permalink(host: str, meeting_id: Any) -> str:
    if host and meeting_id is not None and str(meeting_id).strip():
        return f"https://{host}/Portal/MeetingInformation.aspx?Org=Cal&Id={meeting_id}"
    return f"https://{host}/Portal/" if host else ""


def parse_meetings_json(payload: Any, host: str) -> List[Dict[str, Any]]:
    """Parses Diligent Community `MeetingsService.svc/meetings` JSON into normalized meeting dicts."""
    if isinstance(payload, dict):
        items = payload.get("d") or payload.get("meetings") or payload.get("Meetings") or payload.get("items") or []
    elif isinstance(payload, list):
        items = payload
    else:
        return []

    out: List[Dict[str, Any]] = []
    seen = set()
    for m in items:
        if not isinstance(m, dict):
            continue
        mid = m.get("Id") or m.get("id") or m.get("MeetingId") or m.get("meetingId")
        title = (
            m.get("Title")
            or m.get("Name")
            or m.get("MeetingTypeName")
            or m.get("title")
            or m.get("Description")
            or "Board Meeting"
        )
        title = re.sub(r"\s+", " ", str(title)).strip()
        mdate = parse_diligent_date(
            m.get("Date")
            or m.get("MeetingDate")
            or m.get("StartDate")
            or m.get("Start")
            or m.get("date")
        )
        if not mdate:
            continue

        permalink = build_meeting_permalink(host, mid)
        key = (mid or title.lower(), mdate)
        if key in seen:
            continue
        seen.add(key)

        has_minutes = bool(
            m.get("HasMinutes")
            or m.get("MinutesId")
            or m.get("MinutesUrl")
            or "minute" in str(m.get("DocumentType") or "").lower()
        )
        minutes_url = m.get("MinutesUrl") or m.get("MinutesPdfUrl") or ""
        agenda_url = m.get("AgendaUrl") or m.get("AgendaPdfUrl") or ""
        if minutes_url and not str(minutes_url).startswith("http"):
            minutes_url = urljoin(f"https://{host}/", str(minutes_url))
        if agenda_url and not str(agenda_url).startswith("http"):
            agenda_url = urljoin(f"https://{host}/", str(agenda_url))

        out.append(
            {
                "external_id": f"diligent:{host}:{mid or hashlib.sha1((title + mdate).encode()).hexdigest()[:10]}",
                "meeting_id": str(mid or ""),
                "title": title,
                "meeting_date": mdate,
                "permalink": permalink,
                "has_minutes": has_minutes,
                "minutes_url": str(minutes_url or ""),
                "agenda_url": str(agenda_url or ""),
            }
        )
    return out


def parse_portal_html_fallback(raw_html: str, host: str) -> List[Dict[str, Any]]:
    """Fallback parser if a tenant restricts MeetingsService.svc and only serves Portal HTML."""
    out: List[Dict[str, Any]] = []
    seen = set()
    link_re = re.compile(
        r'<a[^>]+href=["\']([^"\']*MeetingInformation\.aspx\?[^"\']*?\bId=(\d+)[^"\']*)["\'][^>]*>(.*?)</a>',
        re.I | re.S,
    )
    for m in link_re.finditer(raw_html or ""):
        mid = m.group(2)
        txt = html_lib.unescape(re.sub(r"<[^>]+>", " ", m.group(3)))
        txt = re.sub(r"\s+", " ", txt).strip()
        mdate = parse_diligent_date(txt)
        if not mdate:
            window = raw_html[max(0, m.start() - 160) : min(len(raw_html), m.end() + 160)]
            window_txt = re.sub(r"<[^>]+>", " ", window)
            m_d = re.search(r"([A-Z][a-z]+\s+\d{1,2},\s+\d{4}|\d{1,2}/\d{1,2}/\d{4}|\d{4}-\d{2}-\d{2})", window_txt)
            if m_d:
                mdate = parse_diligent_date(m_d.group(1))
        if not mdate or mid in seen:
            continue
        seen.add(mid)
        out.append(
            {
                "external_id": f"diligent:{host}:{mid}",
                "meeting_id": mid,
                "title": txt or "Board Meeting",
                "meeting_date": mdate,
                "permalink": build_meeting_permalink(host, mid),
                "has_minutes": False,
                "minutes_url": "",
                "agenda_url": "",
            }
        )
    return out


class DiligentAdapter:
    """Reusable multi-tenant adapter for Diligent Community & CivicWeb portals."""

    adapter_type = "diligent"

    def __init__(self, timeout: int = 18) -> None:
        self.timeout = timeout

    def fetch_meetings(
        self,
        portal_url: str,
        vendor_tenant: str = "",
        days_back: int = 120,
        days_ahead: int = 90,
    ) -> List[Dict[str, Any]]:
        host = extract_host(portal_url, vendor_tenant)
        if not host:
            raise ValueError("DiligentAdapter requires a portal_url or vendor_tenant")

        today = date.today()
        dt_from = (today - timedelta(days=days_back)).isoformat()
        dt_to = (today + timedelta(days=days_ahead)).isoformat()

        api_url = f"https://{host}/Services/MeetingsService.svc/meetings"
        last_status = None
        for params in ({"from": dt_from, "to": dt_to}, None):
            try:
                r = requests.get(api_url, params=params, headers=HDRS, timeout=self.timeout)
                last_status = r.status_code
                if r.status_code == 200:
                    ct = (r.headers.get("Content-Type") or "").lower()
                    if "json" in ct or r.text.lstrip().startswith(("[", "{")):
                        parsed = parse_meetings_json(r.json(), host)
                        if parsed:
                            return parsed
            except Exception:
                continue

        portal_root = f"https://{host}/Portal/"
        r_html = requests.get(portal_root, headers=HDRS, timeout=self.timeout)
        r_html.raise_for_status()
        parsed_html = parse_portal_html_fallback(r_html.text, host)
        if parsed_html:
            return parsed_html

        if last_status and last_status >= 400:
            raise RuntimeError(f"Diligent endpoint returned HTTP {last_status} for {host}")
        return []

    def fetch_meeting_text(self, meeting_permalink: str) -> str:
        """Extracts clean readable text from a Diligent MeetingInformation.aspx page."""
        r = requests.get(meeting_permalink, headers=HDRS, timeout=self.timeout)
        if r.status_code != 200:
            return ""
        return _html_to_clean_text(r.text)

    def sync_jurisdiction_to_db(
        self,
        conn: sqlite3.Connection,
        jurisdiction_id: str,
        portal_url: str,
        vendor_tenant: str = "",
        days_back: int = 120,
        days_ahead: int = 90,
        fetch_text_limit: int = 6,
        force: bool = False,
    ) -> Dict[str, Any]:
        ensure_health_schema(conn)
        if not force and should_skip_circuit_breaker(conn, jurisdiction_id):
            return {"jurisdiction_id": jurisdiction_id, "skipped": "circuit_breaker_open"}

        try:
            meetings = self.fetch_meetings(
                portal_url=portal_url,
                vendor_tenant=vendor_tenant,
                days_back=days_back,
                days_ahead=days_ahead,
            )
        except Exception as exc:
            cb = record_adapter_outcome(conn, jurisdiction_id, success=False, error_msg=str(exc))
            return {"jurisdiction_id": jurisdiction_id, "error": str(exc), "circuit_breaker": cb}

        record_adapter_outcome(conn, jurisdiction_id, success=True)

        doc_cols = {r[1] for r in conn.execute("PRAGMA table_info(documents)").fetchall()}
        today_str = date.today().isoformat()
        inserted = 0
        text_fetched = 0

        for m in meetings:
            is_past = m["meeting_date"] <= today_str
            doc_type = "minutes" if (is_past and m["has_minutes"]) else "agenda"
            permalink = m["permalink"]

            exists = conn.execute(
                """
                SELECT doc_id FROM documents
                WHERE jurisdiction_id = ?
                  AND LOWER(doc_type) = ?
                  AND (source_url = ? OR canonical_url = ? OR (meeting_date = ? AND title = ?))
                LIMIT 1
                """,
                (jurisdiction_id, doc_type, permalink, permalink, m["meeting_date"], m["title"]),
            ).fetchone()
            if exists:
                continue

            raw_text = ""
            if is_past and text_fetched < fetch_text_limit:
                try:
                    raw_text = self.fetch_meeting_text(permalink)
                    if raw_text:
                        text_fetched += 1
                except Exception:
                    raw_text = ""

            status = "pending" if (doc_type == "minutes" or (is_past and len(raw_text) >= 400)) else "indexed"
            row_data: Dict[str, Any] = {
                "jurisdiction_id": jurisdiction_id,
                "doc_type": doc_type,
                "title": m["title"],
                "meeting_date": m["meeting_date"],
                "source_url": permalink,
                "canonical_url": permalink,
                "url_status": "ok",
                "status": status,
            }
            if "raw_text" in doc_cols:
                row_data["raw_text"] = raw_text
            if "content_hash" in doc_cols:
                row_data["content_hash"] = hashlib.sha256(
                    f"{jurisdiction_id}|{doc_type}|{m['meeting_date']}|{m['title']}".encode("utf-8")
                ).hexdigest()[:32]
            if "external_id" in doc_cols:
                row_data["external_id"] = m["external_id"]

            usable = {k: v for k, v in row_data.items() if k in doc_cols}
            cols_sql = ", ".join(usable.keys())
            placeholders = ", ".join("?" for _ in usable)
            conn.execute(f"INSERT INTO documents ({cols_sql}) VALUES ({placeholders})", tuple(usable.values()))
            inserted += 1

        conn.commit()
        return {
            "jurisdiction_id": jurisdiction_id,
            "meetings_found": len(meetings),
            "documents_inserted": inserted,
            "text_fetched": text_fetched,
        }


def sync_all_diligent_jurisdictions(
    db_path: str = "core_civic.db",
    jurisdiction_id: Optional[str] = None,
    force: bool = False,
) -> List[Dict[str, Any]]:
    conn = sqlite3.connect(db_path)
    ensure_health_schema(conn)
    adapter = DiligentAdapter()

    sql = (
        "SELECT ocd_division_id, COALESCE(portal_url, ''), COALESCE(vendor_tenant, '') "
        "FROM jurisdictions WHERE status = 'active' AND LOWER(adapter_type) = 'diligent'"
    )
    params: Tuple[Any, ...] = ()
    if jurisdiction_id:
        sql += " AND ocd_division_id = ?"
        params = (jurisdiction_id,)

    results = []
    for jid, purl, tenant in conn.execute(sql, params).fetchall():
        results.append(adapter.sync_jurisdiction_to_db(conn, jid, purl, tenant, force=force))
    conn.close()
    return results


def main() -> None:
    parser = argparse.ArgumentParser(description="Sync Diligent Community / CivicWeb jurisdictions")
    parser.add_argument("--db", default="core_civic.db")
    parser.add_argument("--jurisdiction", default=None)
    parser.add_argument("--sync-all", action="store_true")
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    res = sync_all_diligent_jurisdictions(args.db, jurisdiction_id=args.jurisdiction, force=args.force)
    print("[DILIGENT]", json.dumps(res, indent=2))


if __name__ == "__main__":
    main()
