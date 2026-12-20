from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

from civicpulse.adapters import get_adapter
from civicpulse.db import get_connection, init_db


def should_skip_circuit_breaker(
    consecutive_failures: int,
    last_polled_at: Optional[str],
    now_dt: Optional[datetime] = None,
    *,
    force: bool = False,
) -> tuple[bool, int]:
    """
    Exponential-backoff circuit breaker for repeatedly failing portals.
    After >= 3 consecutive failures, skips polling for min(7, 2**(failures-2)) days
    (2d -> 4d -> 7d) unless force=True.
    """
    if force or consecutive_failures < 3 or not last_polled_at:
        return False, 0
    backoff_days = min(7, 2 ** (consecutive_failures - 2))
    try:
        raw = str(last_polled_at).strip().replace("Z", "+00:00")
        last_dt = datetime.fromisoformat(raw)
        if last_dt.tzinfo is None:
            last_dt = last_dt.replace(tzinfo=timezone.utc)
        now = now_dt or datetime.now(timezone.utc)
        if now < last_dt + timedelta(days=backoff_days):
            return True, backoff_days
    except Exception:
        return False, 0
    return False, backoff_days


def run_watcher(
    db_path: Optional[str] = None,
    year: Optional[int] = None,
    limit_per_jur: int = 25,
    jurisdiction_id: Optional[str] = None,
    force: bool = False,
) -> Dict[str, int]:
    """Polls all active jurisdictions using the unified adapter registry with circuit-breaker backoff."""
    init_db(db_path)
    now_dt = datetime.now(timezone.utc)
    target_year = year or now_dt.year
    now_iso = now_dt.strftime("%Y-%m-%dT%H:%M:%SZ")

    conn = get_connection(db_path)
    stats = {
        "polled": 0,
        "inserted": 0,
        "skipped_adapters": 0,
        "skipped_circuit_breaker": 0,
        "errors": 0,
    }
    try:
        jcols = {r[1] for r in conn.execute("PRAGMA table_info(jurisdictions)").fetchall()}
        has_health_cols = {"health_status", "consecutive_failures", "last_success_at", "last_error"}.issubset(jcols)

        if jurisdiction_id:
            jurs = conn.execute(
                "SELECT * FROM jurisdictions WHERE ocd_division_id = ? AND LOWER(COALESCE(status, 'active')) = 'active'",
                (jurisdiction_id,),
            ).fetchall()
        else:
            jurs = conn.execute(
                "SELECT * FROM jurisdictions WHERE LOWER(COALESCE(status, 'active')) = 'active' ORDER BY name ASC"
            ).fetchall()

        for jur in jurs:
            div_id = jur["ocd_division_id"]
            adapter_name = (jur["adapter_type"] or "").lower()
            adapter = get_adapter(adapter_name)
            if not adapter:
                stats["skipped_adapters"] += 1
                continue

            consec_fails = int(jur["consecutive_failures"] or 0) if has_health_cols else 0
            skip_cb, backoff_d = should_skip_circuit_breaker(
                consec_fails,
                jur["last_polled_at"] if "last_polled_at" in jcols else None,
                now_dt=now_dt,
                force=force or bool(jurisdiction_id),
            )
            if skip_cb:
                stats["skipped_circuit_breaker"] += 1
                print(
                    f"[WATCH][CIRCUIT-OPEN] Skipping {jur['name']} ({adapter_name}): "
                    f"{consec_fails} consecutive failures (backoff {backoff_d}d)"
                )
                continue

            stats["polled"] += 1
            try:
                docs = adapter.fetch_documents(
                    jurisdiction_id=div_id,
                    portal_url=jur["portal_url"] or "",
                    year=target_year,
                    limit=limit_per_jur,
                )
                for doc in docs:
                    cur = conn.execute(
                        """
                        INSERT OR IGNORE INTO documents
                        (jurisdiction_id, external_id, meeting_date, doc_type, title, source_url, content_hash, raw_text, status)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending')
                        """,
                        (
                            doc.jurisdiction_id,
                            doc.external_id,
                            doc.meeting_date,
                            doc.doc_type,
                            doc.title,
                            doc.source_url,
                            doc.content_hash,
                            doc.raw_text,
                        ),
                    )
                    if cur.rowcount > 0:
                        stats["inserted"] += 1
                if has_health_cols:
                    conn.execute(
                        """
                        UPDATE jurisdictions
                        SET last_polled_at = ?, last_success_at = ?, health_status = 'healthy',
                            consecutive_failures = 0, last_error = ''
                        WHERE ocd_division_id = ?
                        """,
                        (now_iso, now_iso, div_id),
                    )
                else:
                    conn.execute(
                        "UPDATE jurisdictions SET last_polled_at = ? WHERE ocd_division_id = ?",
                        (now_iso, div_id),
                    )
                conn.commit()
                print(f"[WATCH] {jur['name']} ({adapter_name}): fetched {len(docs)} doc(s)")
            except Exception as exc:
                stats["errors"] += 1
                if has_health_cols:
                    new_fails = consec_fails + 1
                    new_health = "failing" if new_fails >= 3 else "degraded"
                    conn.execute(
                        """
                        UPDATE jurisdictions
                        SET last_polled_at = ?, health_status = ?, consecutive_failures = ?, last_error = ?
                        WHERE ocd_division_id = ?
                        """,
                        (now_iso, new_health, new_fails, str(exc)[:240], div_id),
                    )
                    conn.commit()
                print(f"[WATCH][WARN] {jur['name']} ({adapter_name}) failed: {exc}")
        return stats
    finally:
        conn.close()
