"""Link-Health Verifier, URL Canonicalizer & Adapter Circuit Breaker.

Eliminates breakable deep links across CivicPulse:
  1. Canonicalizes ephemeral/raw vendor URLs (Azure SAS tokens, FileStream.ashx,
     raw api.civicclerk.com / webapi.legistar.com / MeetingsService.svc) into
     permanent human-readable portal routes or verified root portal URLs.
  2. Maintains an SQLite circuit breaker on `jurisdictions` (`health_status`,
     `consecutive_failures`, `last_success_at`, `last_error`) so broken portals
     degrade cleanly after 3 consecutive failures instead of hammering endpoints.
  3. Runs polite, rate-limited HTTP probes (`--probe`) to flag dead URLs in
     SQLite and rewrites dead/ephemeral deep links inside `public/data/*.json`
     back to verified root `portal_url` values before deploy.
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

import requests

HDRS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
}

FAKE_DOMAIN_PATTERNS = (
    "example.com",
    "example.org",
    "city.gov",
    "localhost",
    "127.0.0.1",
)

EPHEMERAL_URL_PATTERNS = (
    "blob.core.windows.net",
    "filestream.ashx",
    "view.ashx",
    "api.civicclerk.com",
    "webapi.legistar.com",
    "services/meetingsservice.svc",
    "sig=",
    "sv=20",
)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def ensure_health_schema(conn: sqlite3.Connection) -> Dict[str, List[str]]:
    """Idempotently adds link-health, durable-anchor, and circuit-breaker columns."""
    added: Dict[str, List[str]] = {}

    def _add_cols(table: str, col_defs: List[Tuple[str, str]]) -> None:
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone()
        if not exists:
            return
        existing_cols = {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        for col_name, col_sql in col_defs:
            if col_name not in existing_cols:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {col_name} {col_sql}")
                added.setdefault(table, []).append(col_name)

    _add_cols(
        "jurisdictions",
        [
            ("health_status", "TEXT DEFAULT 'healthy'"),
            ("consecutive_failures", "INTEGER DEFAULT 0"),
            ("last_success_at", "TEXT"),
            ("last_error", "TEXT"),
            ("vendor_tenant", "TEXT"),
            ("official_domain", "TEXT"),
        ],
    )
    _add_cols(
        "documents",
        [
            ("url_status", "TEXT DEFAULT 'unknown'"),
            ("canonical_url", "TEXT"),
            ("url_checked_at", "TEXT"),
        ],
    )
    _add_cols(
        "events",
        [
            ("url_status", "TEXT DEFAULT 'unknown'"),
            ("canonical_url", "TEXT"),
        ],
    )
    conn.commit()
    return added


def is_ephemeral_or_raw_url(url: str) -> bool:
    u = (url or "").strip().lower()
    if not u:
        return True
    if any(tok in u for tok in FAKE_DOMAIN_PATTERNS):
        return True
    if any(tok in u for tok in EPHEMERAL_URL_PATTERNS):
        return True
    if "se=" in u and "sp=" in u:
        return True
    return False


def canonicalize_url(
    url: str,
    portal_url: str = "",
    adapter_type: str = "",
    vendor_tenant: str = "",
) -> str:
    """Converts fragile/raw/expiring vendor links into durable human-facing URLs."""
    raw = (url or "").strip()
    fallback = (portal_url or "").strip()
    if fallback and any(tok in fallback.lower() for tok in FAKE_DOMAIN_PATTERNS):
        fallback = ""

    if not raw or any(tok in raw.lower() for tok in FAKE_DOMAIN_PATTERNS):
        return fallback

    low = raw.lower()

    # 1. CivicClerk raw API or expiring Azure blob SAS URL -> permanent event route or portal root
    if "api.civicclerk.com" in low or ("blob.core.windows.net" in low and ("civicclerk" in low or adapter_type == "civicclerk")):
        m_tenant = re.search(r"https?://([a-z0-9-]+)\.api\.civicclerk\.com", raw, re.I)
        tenant = vendor_tenant or (m_tenant.group(1) if m_tenant else "")
        if not tenant and fallback:
            m_fb = re.search(r"https?://([a-z0-9-]+)\.portal\.civicclerk\.com", fallback, re.I)
            if m_fb:
                tenant = m_fb.group(1)
        m_ev = re.search(r"/events?/(\d+)", raw, re.I)
        if tenant and m_ev:
            return f"https://{tenant}.portal.civicclerk.com/event/{m_ev.group(1)}/files"
        if tenant:
            return f"https://{tenant}.portal.civicclerk.com/"
        return fallback

    # 2. Generic Azure SAS / expiring signed blob -> safe portal root
    if "blob.core.windows.net" in low or ("sig=" in low and "se=" in low):
        return fallback

    # 3. Legistar raw WebAPI -> permanent human-readable Legistar calendar / legislation page
    if "webapi.legistar.com" in low:
        m_client = re.search(r"/v1/([^/]+)/", raw, re.I)
        client = vendor_tenant or (m_client.group(1) if m_client else "")
        m_matter = re.search(r"/matters/(\d+)", raw, re.I)
        if client and m_matter:
            return f"https://{client}.legistar.com/LegislationDetail.aspx?ID={m_matter.group(1)}"
        if client:
            return f"https://{client}.legistar.com/Calendar.aspx"
        return fallback

    # 4. eSCRIBE WAF-blocked FileStream.ashx -> permanent portal root
    if "filestream.ashx" in low or "view.ashx" in low:
        return fallback

    # 5. Diligent Community / CivicWeb raw WCF service endpoint -> permanent Portal meeting link
    if "services/meetingsservice.svc" in low:
        parsed = urlparse(raw)
        host = parsed.netloc
        m_id = re.search(r"(?:id|meetingid)=(\d+)", raw, re.I)
        if host and m_id:
            return f"https://{host}/Portal/MeetingInformation.aspx?Org=Cal&Id={m_id.group(1)}"
        if host:
            return f"https://{host}/Portal/"
        return fallback

    # 6. Validate scheme
    if not raw.startswith(("http://", "https://")):
        return fallback

    return raw


def record_adapter_outcome(
    conn: sqlite3.Connection,
    jurisdiction_id: str,
    success: bool,
    error_msg: str = "",
    http_status: Optional[int] = None,
    failure_threshold: int = 3,
) -> Dict[str, Any]:
    """Updates adapter circuit-breaker state on `jurisdictions`."""
    ensure_health_schema(conn)
    now = _utc_now_iso()
    if success:
        conn.execute(
            """
            UPDATE jurisdictions
            SET health_status = 'healthy',
                consecutive_failures = 0,
                last_success_at = ?,
                last_error = ''
            WHERE ocd_division_id = ?
            """,
            (now, jurisdiction_id),
        )
        conn.commit()
        return {"jurisdiction_id": jurisdiction_id, "health_status": "healthy", "consecutive_failures": 0}

    row = conn.execute(
        "SELECT COALESCE(consecutive_failures, 0) FROM jurisdictions WHERE ocd_division_id = ?",
        (jurisdiction_id,),
    ).fetchone()
    fails = int(row[0]) + 1 if row else 1
    if http_status in (404, 410) and fails >= failure_threshold:
        status = "portal_changed"
    elif fails >= failure_threshold:
        status = "degraded"
    else:
        status = "healthy"

    conn.execute(
        """
        UPDATE jurisdictions
        SET health_status = ?,
            consecutive_failures = ?,
            last_error = ?
        WHERE ocd_division_id = ?
        """,
        (status, fails, (error_msg or "")[:300], jurisdiction_id),
    )
    conn.commit()
    return {
        "jurisdiction_id": jurisdiction_id,
        "health_status": status,
        "consecutive_failures": fails,
        "last_error": (error_msg or "")[:300],
    }


def should_skip_circuit_breaker(
    conn: sqlite3.Connection,
    jurisdiction_id: str,
    cooldown_hours: int = 72,
) -> bool:
    """Returns True if a portal is degraded/portal_changed and still within cooldown."""
    ensure_health_schema(conn)
    row = conn.execute(
        "SELECT health_status, last_success_at FROM jurisdictions WHERE ocd_division_id = ?",
        (jurisdiction_id,),
    ).fetchone()
    if not row:
        return False
    status, last_ok = row[0] or "healthy", row[1]
    if status not in ("degraded", "portal_changed"):
        return False
    if not last_ok:
        return True
    try:
        dt = datetime.fromisoformat(last_ok.replace("Z", "+00:00"))
        if datetime.now(timezone.utc) - dt >= timedelta(hours=cooldown_hours):
            return False  # Allow periodic half-open retry
    except Exception:
        pass
    return True


def probe_url_health(url: str, timeout: int = 10) -> Tuple[str, int, str]:
    """Polite HEAD->GET probe returning (status_label, http_code, detail)."""
    u = (url or "").strip()
    if not u or not u.startswith(("http://", "https://")):
        return "dead", 0, "invalid_or_empty_url"
    if any(tok in u.lower() for tok in FAKE_DOMAIN_PATTERNS):
        return "dead", 0, "placeholder_domain"

    try:
        r = requests.head(u, headers=HDRS, timeout=timeout, allow_redirects=True)
        code = r.status_code
        if code in (405, 403, 400, 501):
            r = requests.get(u, headers=HDRS, timeout=timeout, allow_redirects=True, stream=True)
            code = r.status_code
            r.close()
        if 200 <= code < 300:
            return "ok", code, ""
        if code in (404, 410):
            return "dead", code, f"http_{code}"
        if code == 403:
            return "blocked", code, "waf_403"
        if code >= 500:
            return "degraded", code, f"http_{code}"
        return "ok", code, f"http_{code}"
    except requests.exceptions.Timeout:
        return "degraded", 0, "timeout"
    except requests.exceptions.RequestException as exc:
        return "dead", 0, str(exc)[:120]


def canonicalize_database_urls(conn: sqlite3.Connection) -> Dict[str, int]:
    """Backfills durable `canonical_url` on `documents` and `events` in SQLite."""
    ensure_health_schema(conn)
    jmap = {}
    for jid, purl, adapter, tenant in conn.execute(
        "SELECT ocd_division_id, COALESCE(portal_url, ''), COALESCE(adapter_type, ''), COALESCE(vendor_tenant, '') "
        "FROM jurisdictions"
    ).fetchall():
        jmap[jid] = (purl, adapter, tenant)

    doc_updated = 0
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='documents'").fetchone():
        for doc_id, jid, surl in conn.execute(
            "SELECT doc_id, jurisdiction_id, COALESCE(source_url, '') FROM documents"
        ).fetchall():
            purl, adapter, tenant = jmap.get(jid, ("", "", ""))
            canon = canonicalize_url(surl, purl, adapter, tenant)
            if canon != surl or is_ephemeral_or_raw_url(surl):
                conn.execute(
                    "UPDATE documents SET canonical_url = ? WHERE doc_id = ?",
                    (canon, doc_id),
                )
                doc_updated += 1

    ev_updated = 0
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='events'").fetchone():
        ecols = {r[1] for r in conn.execute("PRAGMA table_info(events)").fetchall()}
        if "source_url" in ecols:
            for ev_id, jid, surl in conn.execute(
                "SELECT event_id, jurisdiction_id, COALESCE(source_url, '') FROM events"
            ).fetchall():
                purl, adapter, tenant = jmap.get(jid, ("", "", ""))
                canon = canonicalize_url(surl, purl, adapter, tenant)
                if canon != surl or is_ephemeral_or_raw_url(surl):
                    conn.execute(
                        "UPDATE events SET canonical_url = ? WHERE event_id = ?",
                        (canon, ev_id),
                    )
                    ev_updated += 1

    conn.commit()
    return {"documents_canonicalized": doc_updated, "events_canonicalized": ev_updated}


def run_live_link_probes(
    conn: sqlite3.Connection,
    max_deep_links_per_jur: int = 3,
    delay_sec: float = 0.25,
    timeout: int = 10,
) -> Dict[str, Any]:
    """Probes active jurisdiction portals and a bounded sample of recent deep URLs."""
    ensure_health_schema(conn)
    now = _utc_now_iso()
    portal_results: List[Dict[str, Any]] = []
    dead_urls: List[str] = []

    jurs = conn.execute(
        "SELECT ocd_division_id, name, COALESCE(portal_url, ''), COALESCE(adapter_type, '') "
        "FROM jurisdictions WHERE status = 'active' ORDER BY name"
    ).fetchall()

    for jid, name, purl, adapter in jurs:
        status, code, detail = probe_url_health(purl, timeout=timeout)
        is_ok = status in ("ok", "blocked")
        cb = record_adapter_outcome(
            conn,
            jid,
            success=is_ok,
            error_msg=detail,
            http_status=code or None,
        )
        portal_results.append(
            {
                "jurisdiction_id": jid,
                "name": name,
                "adapter": adapter,
                "portal_url": purl,
                "probe_status": status,
                "http_code": code,
                "health_status": cb["health_status"],
                "detail": detail,
            }
        )
        time.sleep(delay_sec)

        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='documents'").fetchone():
            docs = conn.execute(
                """
                SELECT doc_id, COALESCE(NULLIF(canonical_url, ''), source_url) AS u
                FROM documents
                WHERE jurisdiction_id = ? AND COALESCE(source_url, '') != ''
                ORDER BY meeting_date DESC, doc_id DESC
                LIMIT ?
                """,
                (jid, max_deep_links_per_jur),
            ).fetchall()
            for doc_id, u in docs:
                if not u or u == purl:
                    continue
                d_stat, _, _ = probe_url_health(u, timeout=timeout)
                conn.execute(
                    "UPDATE documents SET url_status = ?, url_checked_at = ? WHERE doc_id = ?",
                    (d_stat, now, doc_id),
                )
                if d_stat == "dead":
                    dead_urls.append(u)
                time.sleep(delay_sec)

    conn.commit()
    return {
        "checked_at": now,
        "portals_checked": len(portal_results),
        "portals_healthy": sum(1 for r in portal_results if r["probe_status"] in ("ok", "blocked")),
        "portals_failing": sum(1 for r in portal_results if r["probe_status"] in ("dead", "degraded")),
        "dead_deep_urls_flagged": len(dead_urls),
        "portals": portal_results,
    }


def sanitize_public_exports(
    db_path: Path = Path("core_civic.db"),
    public_dir: Path = Path("public"),
    probe_report: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Rewrites ephemeral, raw API, or dead deep links in `public/data/*.json` to durable URLs."""
    conn = sqlite3.connect(db_path)
    ensure_health_schema(conn)

    jmap: Dict[str, Dict[str, str]] = {}
    for jid, purl, adapter, tenant, hstat in conn.execute(
        "SELECT ocd_division_id, COALESCE(portal_url, ''), COALESCE(adapter_type, ''), "
        "COALESCE(vendor_tenant, ''), COALESCE(health_status, 'healthy') FROM jurisdictions"
    ).fetchall():
        jmap[jid] = {
            "portal_url": purl,
            "adapter_type": adapter,
            "vendor_tenant": tenant,
            "health_status": hstat,
        }

    dead_set = set()
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='documents'").fetchone():
        for (u,) in conn.execute(
            "SELECT DISTINCT source_url FROM documents WHERE url_status = 'dead' AND source_url IS NOT NULL"
        ).fetchall():
            dead_set.add(u)
        for (u,) in conn.execute(
            "SELECT DISTINCT canonical_url FROM documents WHERE url_status = 'dead' AND canonical_url IS NOT NULL"
        ).fetchall():
            dead_set.add(u)
    conn.close()

    data_dir = public_dir / "data"
    rewritten_total = 0
    files_touched = 0

    def _fix_url(u: str, jid: str) -> str:
        nonlocal rewritten_total
        if not isinstance(u, str):
            return u
        meta = jmap.get(jid, {})
        purl = meta.get("portal_url", "")
        if u in dead_set:
            if purl and purl != u:
                rewritten_total += 1
                return purl
            return u
        canon = canonicalize_url(
            u,
            portal_url=purl,
            adapter_type=meta.get("adapter_type", ""),
            vendor_tenant=meta.get("vendor_tenant", ""),
        )
        if canon and canon != u:
            rewritten_total += 1
            return canon
        return u

    def _walk_items(items: List[Dict[str, Any]], default_jid: str = "") -> None:
        for it in items:
            if not isinstance(it, dict):
                continue
            jid = it.get("jurisdiction_id") or it.get("ocd_division_id") or default_jid
            for key in ("source_url", "document_url", "agenda_url", "minutes_url"):
                if key in it and isinstance(it[key], str) and it[key]:
                    it[key] = _fix_url(it[key], jid)

    for jf in sorted(data_dir.glob("country_*.json")):
        try:
            before = rewritten_total
            payload = json.loads(jf.read_text(encoding="utf-8"))
            jur = payload.get("jurisdiction") or {}
            jid = jur.get("ocd_division_id") or ""
            if jid in jmap:
                jur["health_status"] = jmap[jid]["health_status"]
            _walk_items(payload.get("events") or [], jid)
            _walk_items(payload.get("upcoming_meetings") or [], jid)
            if rewritten_total > before or jid in jmap:
                from civicpulse.io_utils import safe_write_text

                safe_write_text(jf, json.dumps(payload, indent=2) + "\n")
                files_touched += 1
        except Exception:
            continue

    feed_specs = [
        ("upcoming_meetings.json", ("meetings", "items")),
        ("agenda_previews.json", ("previews", "items")),
        ("planning_early_warning.json", ("hearings", "items", "warnings")),
        ("search_index.json", ("events", "items")),
    ]
    for fname, list_keys in feed_specs:
        fp = data_dir / fname
        if not fp.exists():
            continue
        try:
            before = rewritten_total
            doc = json.loads(fp.read_text(encoding="utf-8"))
            if isinstance(doc, list):
                _walk_items(doc)
            elif isinstance(doc, dict):
                for lk in list_keys:
                    if isinstance(doc.get(lk), list):
                        _walk_items(doc[lk])
            if rewritten_total > before:
                from civicpulse.io_utils import safe_write_text

                safe_write_text(fp, json.dumps(doc, indent=2) + "\n")
                files_touched += 1
        except Exception:
            continue

    report = {
        "generated_at": _utc_now_iso(),
        "links_rewritten_to_durable": rewritten_total,
        "files_sanitized": files_touched,
        "dead_urls_known": len(dead_set),
        "live_probe": probe_report,
    }
    data_dir.mkdir(parents=True, exist_ok=True)
    from civicpulse.io_utils import safe_write_text

    safe_write_text(data_dir / "link_health_report.json", json.dumps(report, indent=2) + "\n")
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description="CivicPulse link-health verifier & URL canonicalizer")
    parser.add_argument("--db", default="core_civic.db")
    parser.add_argument("--public-dir", default="public")
    parser.add_argument("--probe", action="store_true", help="Run live HTTP HEAD/GET link probes")
    parser.add_argument("--canonicalize-only", action="store_true", help="Offline canonicalization & export rewrite only")
    args = parser.parse_args()

    conn = sqlite3.connect(args.db)
    schema_added = ensure_health_schema(conn)
    db_canon = canonicalize_database_urls(conn)
    probe_rep = None
    if args.probe and not args.canonicalize_only:
        probe_rep = run_live_link_probes(conn)
    conn.close()

    exp_rep = sanitize_public_exports(Path(args.db), Path(args.public_dir), probe_report=probe_rep)
    print(
        "[LINK-HEALTH]",
        json.dumps(
            {
                "schema_added": schema_added,
                "db_canonicalized": db_canon,
                "export_sanitized": exp_rep,
            },
            indent=2,
        ),
    )


if __name__ == "__main__":
    main()
