from __future__ import annotations

import re
from datetime import datetime
from typing import List, Optional
from urllib.parse import urljoin, urlparse

import requests

from .base import BaseAdapter, DocumentRecord, ProbeResult, register_adapter

_MONTH_RE = re.compile(
    r"\b(January|February|March|April|May|June|July|August|September|October|November|December)"
    r"\s+(\d{1,2}),?\s+(20\d{2})\b",
    re.IGNORECASE,
)
_CIVICPLUS_DATE_RE = re.compile(r"_(\d{2})(\d{2})(20\d{2})(?:-\d+)?\b")
_ISO_DATE_RE = re.compile(r"\b(20\d{2})[-/](\d{1,2})[-/](\d{1,2})\b")
_US_DATE_RE = re.compile(r"\b(\d{1,2})/(\d{1,2})/(20\d{2})\b")

_DOC_HREF_RE = re.compile(
    r"(/agendacenter/viewfile/|/documentcenter/view/|/archivecenter/viewfile/|\.pdf(?:\?|$))",
    re.IGNORECASE,
)
_NAV_SKIP_RE = re.compile(
    r"(#|javascript:|mailto:|/rss\.aspx|/list\.aspx|/agendacenter/?$|select a category|skip to main|notify me)",
    re.IGNORECASE,
)


def _extract_iso_date(text: str, href: str, fallback_year: int) -> str:
    m = _CIVICPLUS_DATE_RE.search(href)
    if m:
        mm, dd, yyyy = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if 1 <= mm <= 12 and 1 <= dd <= 31:
            return f"{yyyy:04d}-{mm:02d}-{dd:02d}"

    combined = f"{text} {href}"
    m = _ISO_DATE_RE.search(combined)
    if m:
        yyyy, mm, dd = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if 1 <= mm <= 12 and 1 <= dd <= 31:
            return f"{yyyy:04d}-{mm:02d}-{dd:02d}"

    m = _US_DATE_RE.search(combined)
    if m:
        mm, dd, yyyy = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if 1 <= mm <= 12 and 1 <= dd <= 31:
            return f"{yyyy:04d}-{mm:02d}-{dd:02d}"

    m = _MONTH_RE.search(text)
    if m:
        try:
            dt = datetime.strptime(f"{m.group(1)} {m.group(2)} {m.group(3)}", "%B %d %Y")
            return dt.strftime("%Y-%m-%d")
        except ValueError:
            pass

    return f"{fallback_year}-01-01"


def _is_generic_label(label: str) -> bool:
    return label.strip().lower() in {"", "agenda", "minutes", "packet", "download", "view", "pdf", "more"}


@register_adapter("civicplus")
class CivicPlusAdapter(BaseAdapter):
    is_structured = False

    def health_check(self, portal_url: str, year: int) -> ProbeResult:
        try:
            r = requests.get(portal_url, headers=self.headers, timeout=self.timeout, allow_redirects=True)
            has_markers = bool(re.search(r"(agenda|minutes|council|trustees|meeting)", r.text, re.IGNORECASE))
            doc_links = len(set(_DOC_HREF_RE.findall(r.text)))
            ok = r.status_code == 200 and has_markers
            msg = "HTML agenda portal reachable" if ok else "Blocked or no agenda markers"
            return ProbeResult(ok, r.status_code, max(doc_links, 1) if ok else 0, msg, self.name, portal_url)
        except Exception as exc:
            return ProbeResult(False, "ERR", 0, str(exc)[:70], self.name, portal_url)

    def fetch_documents(
        self, jurisdiction_id: str, portal_url: str, year: int, limit: int = 20
    ) -> List[DocumentRecord]:
        r = requests.get(portal_url, headers=self.headers, timeout=self.timeout, allow_redirects=True)
        r.raise_for_status()
        from bs4 import BeautifulSoup

        soup = BeautifulSoup(r.text, "html.parser")
        base_norm = portal_url.rstrip("/").lower()

        # Pass 1: Collect real CivicPlus ViewFile / DocumentCenter / PDF links,
        # merging duplicate hrefs so descriptive titles win over generic "Agenda" icons.
        by_href: dict[str, tuple[str, str]] = {}
        order: list[str] = []

        for a in soup.find_all("a", href=True):
            raw_href = (a.get("href") or "").strip()
            if not raw_href or raw_href.startswith(("#", "javascript:", "mailto:")):
                continue
            href = urljoin(portal_url, raw_href)
            parsed = urlparse(href)
            if parsed.fragment and not _DOC_HREF_RE.search(parsed.path):
                continue
            if href.rstrip("/").lower() == base_norm:
                continue
            if _NAV_SKIP_RE.search(href) and not _DOC_HREF_RE.search(href):
                continue
            if not _DOC_HREF_RE.search(href):
                continue

            text = " ".join(a.get_text(" ").split()).strip()
            aria = " ".join((a.get("aria-label") or "").split()).strip()
            best_title = text if not _is_generic_label(text) else (aria or text)

            if href not in by_href:
                by_href[href] = (best_title, aria)
                order.append(href)
            else:
                prev_title, prev_aria = by_href[href]
                if _is_generic_label(prev_title) and not _is_generic_label(best_title):
                    by_href[href] = (best_title, aria or prev_aria)
                elif not prev_aria and aria:
                    by_href[href] = (prev_title, aria)

        docs: List[DocumentRecord] = []
        for href in order:
            title, aria = by_href[href]
            context_text = f"{title} {aria}".strip()
            doc_type = (
                "minutes"
                if re.search(r"(/minutes/|minute)", f"{context_text} {href}", re.IGNORECASE)
                else "agenda"
            )
            mdate = _extract_iso_date(context_text, href, year)
            clean_title = re.sub(r"\.\s*View\s+(Agenda|Minutes).*$", "", title, flags=re.IGNORECASE).strip()
            docs.append(
                DocumentRecord(
                    jurisdiction_id=jurisdiction_id,
                    external_id=f"civicplus_{len(docs) + 1}_{href[-24:]}",
                    meeting_date=mdate,
                    doc_type=doc_type,
                    title=(clean_title or f"Public {doc_type.title()}")[:120],
                    source_url=href,
                )
            )
            if len(docs) >= limit:
                break
        return docs
