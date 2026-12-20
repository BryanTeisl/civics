"""Autonomous failure triage that converts pipeline/parity failures into deduplicated agent_jobs.

Scans SQLite (jurisdictions, documents, events) and public/data/parity_report.json
for actionable failures and enqueues typed self-healing jobs for the local swarm:
  - Broken/failing active portals        -> agent_adapter
  - Dead-letter minutes documents        -> agent_votes (capped per run)
  - Active jurisdictions with 0 events   -> agent_adapter / agent_votes
  - Parity gate failures (critical/warn) -> recommended agent (spatial/roster/adapter/votes/briefing)

Idempotent: never duplicates a job whose (job_type, target_ref) is already queued or running.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from civicpulse.agents.swarm import connect_swarm_db, enqueue_swarm_job, ensure_swarm_schema

RECOMMENDED_TO_JOB_TYPE: Dict[str, str] = {
    "adapter": "agent_adapter",
    "roster": "agent_roster",
    "spatial": "agent_spatial",
    "votes": "agent_votes",
    "briefing": "agent_briefing",
}


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _slug(jurisdiction_id: str) -> str:
    return str(jurisdiction_id or "").split(":")[-1].strip().lower() or "unknown"


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    return (
        conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone()
        is not None
    )


def _table_cols(conn: sqlite3.Connection, name: str) -> Set[str]:
    if not _table_exists(conn, name):
        return set()
    return {r[1] for r in conn.execute(f"PRAGMA table_info({name})").fetchall()}


def _existing_targets(conn: sqlite3.Connection) -> Set[Tuple[str, str, str]]:
    if not _table_exists(conn, "agent_jobs"):
        return set()
    rows = conn.execute(
        "SELECT job_type, COALESCE(jurisdiction_id, ''), target_ref FROM agent_jobs"
    ).fetchall()
    return {(str(r[0]), str(r[1]), str(r[2])) for r in rows}


def resolve_healed_triage_jobs(
    conn: sqlite3.Connection,
    *,
    parity_path: Optional[Path | str] = None,
    dry_run: bool = False,
) -> List[Dict[str, Any]]:
    """
    Closed-loop self-healing verification: automatically marks open `triage:*` jobs
    as `approved` once their underlying condition has been resolved.
    """
    if not _table_exists(conn, "agent_jobs"):
        return []

    open_jobs = conn.execute(
        """
        SELECT job_id, job_type, jurisdiction_id, target_ref, status
        FROM agent_jobs
        WHERE target_ref LIKE 'triage:%'
          AND status IN ('queued', 'dead_letter', 'failed', 'quarantined', 'needs_review')
        """
    ).fetchall()
    if not open_jobs:
        return []

    parity_dual: Dict[str, Any] = {}
    if parity_path and Path(parity_path).exists():
        try:
            parity_dual = (json.loads(Path(parity_path).read_text(encoding="utf-8")) or {}).get("dual_layer") or {}
        except Exception:
            parity_dual = {}

    jcols = _table_cols(conn, "jurisdictions")
    healed: List[Dict[str, Any]] = []
    now = _utc_now()

    for job in open_jobs:
        jid = str(job["jurisdiction_id"] or "")
        tref = str(job["target_ref"] or "")
        reason = ""

        if tref.startswith("triage:zero_events:") and _table_exists(conn, "events"):
            ev_cnt = int(conn.execute("SELECT COUNT(*) FROM events WHERE jurisdiction_id = ?", (jid,)).fetchone()[0])
            if ev_cnt > 0:
                reason = f"Jurisdiction now has {ev_cnt} event(s)"

        elif tref.startswith("triage:adapter:") and _table_exists(conn, "jurisdictions") and "consecutive_failures" in jcols:
            row = conn.execute(
                "SELECT consecutive_failures, COALESCE(health_status,'') FROM jurisdictions WHERE ocd_division_id = ?",
                (jid,),
            ).fetchone()
            if row and int(row[0] or 0) == 0 and str(row[1]).lower() not in ("error", "failing", "broken"):
                reason = "Portal health recovered (consecutive_failures=0)"

        elif tref.startswith("triage:votes:doc:") and _table_exists(conn, "documents"):
            try:
                doc_id = int(tref.split(":")[-1])
                row = conn.execute("SELECT status FROM documents WHERE doc_id = ?", (doc_id,)).fetchone()
                if row and str(row[0]).lower() == "processed":
                    reason = f"Document {doc_id} is now processed"
            except Exception:
                pass

        elif tref.startswith("triage:parity:"):
            parts = tref.split(":")
            if len(parts) >= 4:
                comp = parts[3]
                cval = ((parity_dual.get(jid) or {}).get("internal_gate") or {}).get("components", {}).get(comp)
                if isinstance(cval, dict) and str(cval.get("status") or "").lower() in ("pass", "exempt"):
                    reason = f"Parity component '{comp}' now passes"

        if reason:
            if not dry_run:
                conn.execute(
                    "UPDATE agent_jobs SET status = 'approved', error_log = ?, updated_at = ? WHERE job_id = ?",
                    (f"[AUTO-HEALED] {reason}", now, job["job_id"]),
                )
            healed.append({"job_id": job["job_id"], "target_ref": tref, "reason": reason})

    return healed


def _classify_doc_error(err: str) -> str:
    low = (err or "").lower()
    if "403" in low or "forbidden" in low:
        return "http_403"
    if "404" in low or "not found" in low:
        return "http_404"
    if "timeout" in low or "timed out" in low:
        return "timeout"
    if "json" in low or "decode" in low:
        return "bad_json"
    if "empty" in low or "0 chars" in low or "no text" in low:
        return "empty_pdf"
    return "other"


def triage_failures(
    db_path: Path | str = "core_civic.db",
    *,
    parity_path: Optional[Path | str] = Path("public/data/parity_report.json"),
    out_summary_path: Optional[Path | str] = Path("build/last_triage_report.json"),
    max_dead_letter_jobs: int = 10,
    dry_run: bool = False,
) -> Dict[str, Any]:
    """Inspects DB + parity report and enqueues deduplicated self-healing jobs."""
    db_p = Path(db_path)
    if not dry_run:
        ensure_swarm_schema(db_p)

    conn = connect_swarm_db(db_p)
    candidates: List[Dict[str, Any]] = []
    auto_healed: List[Dict[str, Any]] = []
    try:
        auto_healed = resolve_healed_triage_jobs(conn, parity_path=parity_path, dry_run=dry_run)
        active_targets = _existing_targets(conn)
        jcols = _table_cols(conn, "jurisdictions")

        # 1. Failing / unhealthy active portals -> agent_adapter
        if _table_exists(conn, "jurisdictions"):
            sel_cols = ["ocd_division_id", "name", "adapter_type", "portal_url"]
            for opt in ("health_status", "consecutive_failures", "last_error"):
                if opt in jcols:
                    sel_cols.append(opt)
            rows = conn.execute(
                f"SELECT {', '.join(sel_cols)} FROM jurisdictions WHERE status = 'active'"
            ).fetchall()
            for r in rows:
                rd = dict(r)
                jid = rd["ocd_division_id"]
                fails = int(rd.get("consecutive_failures") or 0)
                health = str(rd.get("health_status") or "").lower()
                last_err = str(rd.get("last_error") or "").strip()
                if fails > 0 or health in ("error", "failing", "broken") or last_err:
                    candidates.append({
                        "category": "portal_health",
                        "job_type": "agent_adapter",
                        "jurisdiction_id": jid,
                        "target_ref": f"triage:adapter:{_slug(jid)}",
                        "priority_score": 85.0,
                        "payload": {
                            "reason": "portal_health_failure",
                            "jurisdiction_name": rd.get("name") or "",
                            "adapter_type": rd.get("adapter_type") or "",
                            "portal_url": rd.get("portal_url") or "",
                            "consecutive_failures": fails,
                            "last_error": last_err[:240],
                        },
                    })

        # 2. Dead-letter minutes documents -> agent_votes (capped per run)
        if _table_exists(conn, "documents"):
            dl_rows = conn.execute(
                """
                SELECT doc_id, jurisdiction_id, meeting_date, title, source_url, error_message
                FROM documents
                WHERE status = 'dead_letter' AND LOWER(COALESCE(doc_type,'')) = 'minutes'
                ORDER BY COALESCE(meeting_date, '') DESC, doc_id DESC
                LIMIT ?
                """,
                (max(0, int(max_dead_letter_jobs)),),
            ).fetchall()
            for r in dl_rows:
                rd = dict(r)
                doc_id = rd["doc_id"]
                jid = rd["jurisdiction_id"]
                err_class = _classify_doc_error(str(rd.get("error_message") or ""))
                candidates.append({
                    "category": f"dead_letter_{err_class}",
                    "job_type": "agent_votes",
                    "jurisdiction_id": jid,
                    "target_ref": f"triage:votes:doc:{doc_id}",
                    "priority_score": 78.0 if err_class in ("http_403", "bad_json", "timeout") else 68.0,
                    "payload": {
                        "reason": f"dead_letter_minutes:{err_class}",
                        "doc_id": doc_id,
                        "meeting_date": rd.get("meeting_date") or "",
                        "title": (rd.get("title") or "")[:140],
                        "source_url": rd.get("source_url") or "",
                        "error_class": err_class,
                        "error_message": str(rd.get("error_message") or "")[:240],
                    },
                })

        # 3. Active jurisdictions with 0 events -> agent_adapter (if no docs) or agent_votes (if docs exist)
        if _table_exists(conn, "jurisdictions") and _table_exists(conn, "events"):
            zero_rows = conn.execute(
                """
                SELECT j.ocd_division_id, j.name, j.adapter_type, j.portal_url,
                       (SELECT COUNT(*) FROM documents d
                        WHERE d.jurisdiction_id = j.ocd_division_id
                          AND LOWER(COALESCE(d.doc_type,'')) = 'minutes') AS min_docs
                FROM jurisdictions j
                WHERE j.status = 'active'
                  AND NOT EXISTS (SELECT 1 FROM events e WHERE e.jurisdiction_id = j.ocd_division_id)
                ORDER BY j.name ASC
                """
            ).fetchall()
            for r in zero_rows:
                rd = dict(r)
                jid = rd["ocd_division_id"]
                min_docs = int(rd.get("min_docs") or 0)
                jtype = "agent_votes" if min_docs > 0 else "agent_adapter"
                candidates.append({
                    "category": "zero_events",
                    "job_type": jtype,
                    "jurisdiction_id": jid,
                    "target_ref": f"triage:zero_events:{_slug(jid)}",
                    "priority_score": 72.0,
                    "payload": {
                        "reason": "zero_events_active_jurisdiction",
                        "jurisdiction_name": rd.get("name") or "",
                        "adapter_type": rd.get("adapter_type") or "",
                        "portal_url": rd.get("portal_url") or "",
                        "minutes_docs_count": min_docs,
                    },
                })
    finally:
        conn.close()

    # 4. Parity gate failures from public/data/parity_report.json
    if parity_path:
        pp = Path(parity_path)
        if pp.exists():
            try:
                raw = json.loads(pp.read_text(encoding="utf-8"))
                dual = raw.get("dual_layer") or {}
                for jid, info in sorted(dual.items()):
                    comps = ((info or {}).get("internal_gate") or {}).get("components") or {}
                    for cname, cval in comps.items():
                        if not isinstance(cval, dict):
                            continue
                        status = str(cval.get("status") or "").lower()
                        severity = str(cval.get("severity") or "info").lower()
                        if status != "fail":
                            continue
                        rec = str(cval.get("recommended_agent") or "").strip().lower()
                        jtype = RECOMMENDED_TO_JOB_TYPE.get(rec)
                        if not jtype:
                            continue
                        candidates.append({
                            "category": f"parity_{severity}",
                            "job_type": jtype,
                            "jurisdiction_id": jid,
                            "target_ref": f"triage:parity:{_slug(jid)}:{cname}",
                            "priority_score": 92.0 if severity == "critical" else 66.0,
                            "payload": {
                                "reason": "parity_gate_fail",
                                "component": cname,
                                "severity": severity,
                                "detail": str(cval.get("detail") or "")[:240],
                                "jurisdiction_name": str((info or {}).get("name") or ""),
                            },
                        })
            except Exception:
                pass

    enqueued: List[Dict[str, Any]] = []
    skipped_existing: List[Dict[str, Any]] = []
    seen_in_batch: Set[Tuple[str, str, str]] = set()
    by_category: Dict[str, int] = {}

    for cand in candidates:
        key = (cand["job_type"], str(cand["jurisdiction_id"] or ""), cand["target_ref"])
        if key in seen_in_batch:
            continue
        seen_in_batch.add(key)
        by_category[cand["category"]] = by_category.get(cand["category"], 0) + 1

        if key in active_targets:
            skipped_existing.append({
                "job_type": cand["job_type"],
                "target_ref": cand["target_ref"],
                "category": cand["category"],
            })
            continue

        job_id: Optional[int] = None
        if not dry_run:
            try:
                job_id = enqueue_swarm_job(
                    db_p,
                    job_type=cand["job_type"],
                    jurisdiction_id=cand["jurisdiction_id"],
                    target_ref=cand["target_ref"],
                    priority_score=cand["priority_score"],
                    payload=cand["payload"],
                )
            except sqlite3.IntegrityError:
                skipped_existing.append({
                    "job_type": cand["job_type"],
                    "target_ref": cand["target_ref"],
                    "category": cand["category"],
                })
                continue
        enqueued.append({
            "job_id": job_id,
            "job_type": cand["job_type"],
            "jurisdiction_id": cand["jurisdiction_id"],
            "target_ref": cand["target_ref"],
            "priority_score": cand["priority_score"],
            "category": cand["category"],
        })

    report: Dict[str, Any] = {
        "generated_at": _utc_now(),
        "dry_run": bool(dry_run),
        "auto_healed_count": len(auto_healed),
        "auto_healed": auto_healed,
        "candidates_found": len(seen_in_batch),
        "enqueued_count": len(enqueued),
        "skipped_existing_count": len(skipped_existing),
        "by_category": by_category,
        "enqueued": enqueued,
        "skipped_existing": skipped_existing,
    }

    if out_summary_path and not dry_run:
        out_p = Path(out_summary_path)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    return report


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Triage CivicPulse failures into deduplicated agent_jobs.")
    parser.add_argument("--db", default="core_civic.db")
    parser.add_argument("--parity", default="public/data/parity_report.json")
    parser.add_argument("--out", default="build/last_triage_report.json")
    parser.add_argument("--max-dead-letter", type=int, default=10)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    rep = triage_failures(
        db_path=args.db,
        parity_path=args.parity,
        out_summary_path=args.out,
        max_dead_letter_jobs=args.max_dead_letter,
        dry_run=args.dry_run,
    )
    mode = "DRY-RUN" if rep["dry_run"] else "ENQUEUED"
    print(
        f"[TRIAGE:{mode}] auto_healed={rep['auto_healed_count']} | candidates={rep['candidates_found']} | "
        f"enqueued={rep['enqueued_count']} | already_active={rep['skipped_existing_count']} | "
        f"categories={json.dumps(rep['by_category'])}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
