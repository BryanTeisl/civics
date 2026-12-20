"""Local administrative backend & allowlisted task runner for CivicPulse Ops Console.

Strictly local-only (lives in scripts/, never deployed to public/).
Provides:
  - Ingestion queue inspection & admin mutations (requeue, skip, fix doc_type, delete)
  - Swarm / agent_jobs inspection & admin mutations (requeue, approve, dismiss, bulk retry)
  - Allowlisted background subprocess runner with live log tailing & kill support
  - System status summary (DB size, git branch/status, active jurisdictions list)
"""
from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Deque, Dict, List, Optional, Sequence, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent
CANONICAL_DOC_TYPES = ("minutes", "agenda")


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _rw_connect(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path), timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA busy_timeout=15000;")
    return conn


def _ro_connect(db_path: Path) -> Optional[sqlite3.Connection]:
    if not db_path.exists():
        return None
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5.0)
    conn.row_factory = sqlite3.Row
    return conn


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    return (
        conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone()
        is not None
    )


def _clamp_int(val: Any, default: int, lo: int, hi: int) -> int:
    try:
        n = int(val)
    except Exception:
        n = default
    return max(lo, min(hi, n))


# ---------------------------------------------------------------------------
# System Info
# ---------------------------------------------------------------------------

def get_admin_system_info(db_path: Path, repo_root: Path = REPO_ROOT) -> Dict[str, Any]:
    db_size_mb = round(db_path.stat().st_size / (1024 * 1024), 2) if db_path.exists() else 0.0
    git_branch = ""
    git_last_commit = ""
    git_dirty_count = 0
    git_status_lines: List[str] = []
    try:
        git_branch = subprocess.check_output(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=repo_root, text=True, timeout=3
        ).strip()
        git_last_commit = subprocess.check_output(
            ["git", "log", "-1", "--oneline"], cwd=repo_root, text=True, timeout=3
        ).strip()
        raw_status = subprocess.check_output(
            ["git", "status", "--short"], cwd=repo_root, text=True, timeout=3
        ).splitlines()
        git_dirty_count = len(raw_status)
        git_status_lines = raw_status[:25]
    except Exception:
        pass

    jurisdictions: List[Dict[str, str]] = []
    conn = _ro_connect(db_path)
    if conn is not None:
        try:
            if _table_exists(conn, "jurisdictions"):
                rows = conn.execute(
                    """
                    SELECT ocd_division_id, name, level, adapter_type, status
                    FROM jurisdictions
                    WHERE status = 'active'
                    ORDER BY name ASC
                    """
                ).fetchall()
                jurisdictions = [dict(r) for r in rows]
        finally:
            conn.close()

    evals_summary = {"golden_total": 0, "golden_verified": 0, "candidates_total": 0}
    gd_path = repo_root / "evals" / "golden_dataset.jsonl"
    if gd_path.exists():
        try:
            gd_lines = [
                json.loads(ln)
                for ln in gd_path.read_text(encoding="utf-8-sig").splitlines()
                if ln.strip()
            ]
            evals_summary["golden_total"] = len(gd_lines)
            evals_summary["golden_verified"] = sum(
                1 for c in gd_lines if (c.get("expected") or {}).get("_verified")
            )
        except Exception:
            pass
    cand_path = repo_root / "evals" / "golden_candidates.jsonl"
    if cand_path.exists():
        try:
            evals_summary["candidates_total"] = sum(
                1 for ln in cand_path.read_text(encoding="utf-8-sig").splitlines() if ln.strip()
            )
        except Exception:
            pass

    return {
        "repo_root": str(repo_root),
        "db_path": str(db_path),
        "db_exists": db_path.exists(),
        "db_size_mb": db_size_mb,
        "git_branch": git_branch,
        "git_last_commit": git_last_commit,
        "git_dirty_count": git_dirty_count,
        "git_status_lines": git_status_lines,
        "active_jurisdictions": jurisdictions,
        "evals": evals_summary,
    }


# ---------------------------------------------------------------------------
# Ingestion Admin
# ---------------------------------------------------------------------------

def get_ingestion_overview(db_path: Path) -> Dict[str, Any]:
    conn = _ro_connect(db_path)
    if conn is None:
        return {"present": False, "summary": {}, "by_type_status": [], "malformed_count": 0, "jurisdictions": []}
    try:
        if not _table_exists(conn, "documents"):
            return {"present": False, "summary": {}, "by_type_status": [], "malformed_count": 0, "jurisdictions": []}

        by_type_status: List[Dict[str, Any]] = []
        summary: Dict[str, Dict[str, int]] = {"minutes": {}, "agenda": {}, "malformed": {}, "all": {}}
        malformed_count = 0

        for r in conn.execute(
            "SELECT LOWER(COALESCE(doc_type,'')) AS dt, COALESCE(status,'unknown') AS st, COUNT(*) AS cnt "
            "FROM documents GROUP BY dt, st ORDER BY dt, st"
        ).fetchall():
            dt, st, cnt = r["dt"], r["st"], int(r["cnt"])
            by_type_status.append({"doc_type": dt, "status": st, "count": cnt})
            summary["all"][st] = summary["all"].get(st, 0) + cnt
            if dt in ("minutes", "agenda"):
                summary[dt][st] = summary[dt].get(st, 0) + cnt
            else:
                summary["malformed"][st] = summary["malformed"].get(st, 0) + cnt
                malformed_count += cnt

        jur_rows: List[Dict[str, Any]] = []
        if _table_exists(conn, "jurisdictions"):
            jurs = conn.execute(
                """
                SELECT ocd_division_id, name, level, adapter_type, health_status,
                       last_polled_at, last_error, portal_url, status
                FROM jurisdictions
                WHERE status = 'active'
                ORDER BY name ASC
                """
            ).fetchall()

            doc_stats: Dict[str, Dict[str, int]] = {}
            for r in conn.execute(
                """
                SELECT jurisdiction_id, LOWER(COALESCE(doc_type,'')) AS dt, COALESCE(status,'unknown') AS st, COUNT(*) AS cnt
                FROM documents
                GROUP BY jurisdiction_id, dt, st
                """
            ).fetchall():
                jid = r["jurisdiction_id"]
                bucket = doc_stats.setdefault(jid, {})
                key = f"{r['dt'] if r['dt'] in ('minutes', 'agenda') else 'other'}_{r['st']}"
                bucket[key] = bucket.get(key, 0) + int(r["cnt"])

            ev_stats: Dict[str, Dict[str, int]] = {}
            if _table_exists(conn, "events"):
                for r in conn.execute(
                    "SELECT jurisdiction_id, COALESCE(qa_status,'ungraded') AS qa, COUNT(*) AS cnt "
                    "FROM events GROUP BY jurisdiction_id, qa"
                ).fetchall():
                    b = ev_stats.setdefault(r["jurisdiction_id"], {"total": 0})
                    b[r["qa"]] = int(r["cnt"])
                    b["total"] += int(r["cnt"])

            rep_stats: Dict[str, int] = {}
            if _table_exists(conn, "entities"):
                for r in conn.execute(
                    "SELECT jurisdiction_id, COUNT(*) AS cnt FROM entities WHERE COALESCE(active,1)=1 GROUP BY jurisdiction_id"
                ).fetchall():
                    rep_stats[r["jurisdiction_id"]] = int(r["cnt"])

            for j in jurs:
                jid = j["ocd_division_id"]
                ds = doc_stats.get(jid, {})
                es = ev_stats.get(jid, {})
                jur_rows.append({
                    "jurisdiction_id": jid,
                    "slug": jid.split(":")[-1],
                    "name": j["name"],
                    "level": j["level"] or "",
                    "adapter_type": j["adapter_type"] or "",
                    "health_status": j["health_status"] or "unknown",
                    "last_polled_at": j["last_polled_at"] or "",
                    "last_error": (j["last_error"] or "")[:180],
                    "portal_url": j["portal_url"] or "",
                    "active_reps": rep_stats.get(jid, 0),
                    "events_total": es.get("total", 0),
                    "events_verified": es.get("verified", 0),
                    "events_needs_review": es.get("needs_review", 0),
                    "minutes_pending": ds.get("minutes_pending", 0),
                    "minutes_processed": ds.get("minutes_processed", 0),
                    "minutes_dead_letter": ds.get("minutes_dead_letter", 0),
                    "minutes_skipped": ds.get("minutes_skipped", 0),
                    "agenda_pending": ds.get("agenda_pending", 0),
                    "agenda_skipped": ds.get("agenda_skipped", 0),
                    "other_docs": sum(v for k, v in ds.items() if k.startswith("other_")),
                })

        return {
            "present": True,
            "summary": summary,
            "by_type_status": by_type_status,
            "malformed_count": malformed_count,
            "jurisdictions": jur_rows,
        }
    finally:
        conn.close()


def query_documents(
    db_path: Path,
    *,
    status: str = "all",
    doc_type: str = "all",
    jurisdiction_id: str = "",
    search: str = "",
    limit: int = 100,
    offset: int = 0,
) -> Dict[str, Any]:
    conn = _ro_connect(db_path)
    if conn is None:
        return {"total": 0, "rows": []}
    try:
        if not _table_exists(conn, "documents"):
            return {"total": 0, "rows": []}

        clauses: List[str] = []
        params: List[Any] = []

        if status and status != "all":
            clauses.append("d.status = ?")
            params.append(status)
        if doc_type == "malformed":
            clauses.append("LOWER(COALESCE(d.doc_type,'')) NOT IN ('minutes', 'agenda')")
        elif doc_type and doc_type != "all":
            clauses.append("LOWER(COALESCE(d.doc_type,'')) = ?")
            params.append(doc_type.lower())
        if jurisdiction_id and jurisdiction_id != "all":
            clauses.append("d.jurisdiction_id = ?")
            params.append(jurisdiction_id)
        if search:
            clauses.append("(COALESCE(d.title,'') LIKE ? OR COALESCE(d.error_message,'') LIKE ? OR COALESCE(d.source_url,'') LIKE ?)")
            like = f"%{search}%"
            params.extend([like, like, like])

        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        total = int(
            conn.execute(f"SELECT COUNT(*) FROM documents d {where}", params).fetchone()[0]
        )

        lim = _clamp_int(limit, 100, 1, 500)
        off = _clamp_int(offset, 0, 0, 100000)
        join_jur = _table_exists(conn, "jurisdictions")
        jur_select = "COALESCE(j.name, d.jurisdiction_id) AS jurisdiction_name" if join_jur else "d.jurisdiction_id AS jurisdiction_name"
        jur_join = "LEFT JOIN jurisdictions j ON j.ocd_division_id = d.jurisdiction_id" if join_jur else ""

        rows = conn.execute(
            f"""
            SELECT d.doc_id, d.jurisdiction_id, {jur_select}, d.meeting_date,
                   d.doc_type, d.title, d.source_url, d.status, d.retry_count,
                   d.error_message, d.created_at, d.processed_at,
                   LENGTH(COALESCE(d.raw_text,'')) AS raw_text_len
            FROM documents d
            {jur_join}
            {where}
            ORDER BY
              CASE d.status WHEN 'dead_letter' THEN 0 WHEN 'pending' THEN 1 WHEN 'skipped' THEN 2 ELSE 3 END,
              COALESCE(d.meeting_date, '') DESC,
              d.doc_id DESC
            LIMIT ? OFFSET ?
            """,
            [*params, lim, off],
        ).fetchall()

        return {
            "total": total,
            "limit": lim,
            "offset": off,
            "rows": [dict(r) for r in rows],
        }
    finally:
        conn.close()


def update_documents(
    db_path: Path,
    doc_ids: Sequence[int],
    action: str,
    *,
    new_doc_type: Optional[str] = None,
) -> Dict[str, Any]:
    ids = [int(i) for i in doc_ids if str(i).strip().isdigit()]
    if not ids:
        return {"ok": False, "error": "No valid doc_ids provided", "affected": 0}

    ph = ",".join("?" for _ in ids)
    conn = _rw_connect(db_path)
    try:
        if action == "requeue":
            cur = conn.execute(
                f"UPDATE documents SET status='pending', retry_count=0, error_message=NULL WHERE doc_id IN ({ph})",
                ids,
            )
        elif action == "skip":
            cur = conn.execute(
                f"UPDATE documents SET status='skipped', error_message=COALESCE(error_message, 'Skipped via Ops Console') WHERE doc_id IN ({ph})",
                ids,
            )
        elif action == "delete":
            cur = conn.execute(f"DELETE FROM documents WHERE doc_id IN ({ph})", ids)
        elif action == "set_doc_type":
            dt = (new_doc_type or "").strip().lower()
            if dt not in CANONICAL_DOC_TYPES:
                return {"ok": False, "error": f"doc_type must be one of {CANONICAL_DOC_TYPES}", "affected": 0}
            cur = conn.execute(f"UPDATE documents SET doc_type=? WHERE doc_id IN ({ph})", [dt, *ids])
        else:
            return {"ok": False, "error": f"Unsupported action: {action}", "affected": 0}
        conn.commit()
        return {"ok": True, "action": action, "affected": int(cur.rowcount)}
    finally:
        conn.close()


def bulk_requeue_documents(
    db_path: Path,
    *,
    status: str = "dead_letter",
    doc_type: str = "minutes",
    jurisdiction_id: str = "",
) -> Dict[str, Any]:
    if status not in ("dead_letter", "skipped"):
        return {"ok": False, "error": "Bulk requeue status must be 'dead_letter' or 'skipped'", "affected": 0}
    clauses = ["status = ?"]
    params: List[Any] = [status]
    if doc_type == "malformed":
        clauses.append("LOWER(COALESCE(doc_type,'')) NOT IN ('minutes', 'agenda')")
    elif doc_type and doc_type != "all":
        clauses.append("LOWER(COALESCE(doc_type,'')) = ?")
        params.append(doc_type.lower())
    if jurisdiction_id and jurisdiction_id != "all":
        clauses.append("jurisdiction_id = ?")
        params.append(jurisdiction_id)

    conn = _rw_connect(db_path)
    try:
        cur = conn.execute(
            f"UPDATE documents SET status='pending', retry_count=0, error_message=NULL WHERE {' AND '.join(clauses)}",
            params,
        )
        conn.commit()
        return {"ok": True, "affected": int(cur.rowcount)}
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Swarm / agent_jobs Admin
# ---------------------------------------------------------------------------

def query_agent_jobs(
    db_path: Path,
    *,
    status: str = "all",
    job_type: str = "all",
    jurisdiction_id: str = "",
    search: str = "",
    limit: int = 120,
) -> Dict[str, Any]:
    conn = _ro_connect(db_path)
    if conn is None:
        return {"total": 0, "rows": [], "counts_by_status": {}, "job_types": []}
    try:
        if not _table_exists(conn, "agent_jobs"):
            return {"total": 0, "rows": [], "counts_by_status": {}, "job_types": []}

        counts_by_status = dict(
            conn.execute("SELECT COALESCE(status,'unknown'), COUNT(*) FROM agent_jobs GROUP BY status").fetchall()
        )
        job_types = [
            r[0] for r in conn.execute("SELECT DISTINCT job_type FROM agent_jobs ORDER BY job_type ASC").fetchall() if r[0]
        ]

        clauses: List[str] = []
        params: List[Any] = []
        if status and status != "all":
            clauses.append("status = ?")
            params.append(status)
        if job_type and job_type != "all":
            clauses.append("job_type = ?")
            params.append(job_type)
        if jurisdiction_id and jurisdiction_id != "all":
            clauses.append("jurisdiction_id = ?")
            params.append(jurisdiction_id)
        if search:
            clauses.append("(COALESCE(target_ref,'') LIKE ? OR COALESCE(error_log,'') LIKE ? OR COALESCE(workflow_id,'') LIKE ?)")
            like = f"%{search}%"
            params.extend([like, like, like])

        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        total = int(conn.execute(f"SELECT COUNT(*) FROM agent_jobs {where}", params).fetchone()[0])
        lim = _clamp_int(limit, 120, 1, 500)
        rows = conn.execute(
            f"""
            SELECT job_id, job_type, jurisdiction_id, target_ref, priority_score, status,
                   attempts, max_attempts, model_used, elapsed_ms, error_log,
                   workflow_id, depends_on_job_id, requires_llm, created_at, updated_at
            FROM agent_jobs
            {where}
            ORDER BY
              CASE status WHEN 'running' THEN 0 WHEN 'queued' THEN 1 WHEN 'dead_letter' THEN 2 WHEN 'quarantined' THEN 3 WHEN 'blocked' THEN 4 ELSE 5 END,
              COALESCE(updated_at, '') DESC,
              job_id DESC
            LIMIT ?
            """,
            [*params, lim],
        ).fetchall()
        out_rows = []
        for r in rows:
            d = dict(r)
            d["jurisdiction_slug"] = str(d.get("jurisdiction_id") or "").split(":")[-1]
            out_rows.append(d)
        return {
            "total": total,
            "rows": out_rows,
            "counts_by_status": counts_by_status,
            "job_types": job_types,
        }
    finally:
        conn.close()


def update_agent_jobs(db_path: Path, job_ids: Sequence[int], action: str) -> Dict[str, Any]:
    ids = [int(i) for i in job_ids if str(i).strip().isdigit()]
    if not ids:
        return {"ok": False, "error": "No valid job_ids provided", "affected": 0}
    ph = ",".join("?" for _ in ids)
    now = _utc_now()
    conn = _rw_connect(db_path)
    try:
        if action == "requeue":
            cur = conn.execute(
                f"UPDATE agent_jobs SET status='queued', attempts=0, error_log='', updated_at=? WHERE job_id IN ({ph})",
                [now, *ids],
            )
        elif action == "approve":
            cur = conn.execute(
                f"UPDATE agent_jobs SET status='approved', updated_at=? WHERE job_id IN ({ph})",
                [now, *ids],
            )
        elif action == "dismiss":
            cur = conn.execute(
                f"UPDATE agent_jobs SET status='needs_review', error_log=COALESCE(error_log,'') || ' [Dismissed via Ops Console]', updated_at=? WHERE job_id IN ({ph})",
                [now, *ids],
            )
        elif action == "delete":
            cur = conn.execute(f"DELETE FROM agent_jobs WHERE job_id IN ({ph})", ids)
        else:
            return {"ok": False, "error": f"Unsupported action: {action}", "affected": 0}
        conn.commit()
        return {"ok": True, "action": action, "affected": int(cur.rowcount)}
    finally:
        conn.close()


def bulk_requeue_agent_jobs(
    db_path: Path,
    *,
    statuses: Sequence[str] = ("dead_letter", "failed", "quarantined", "blocked"),
    job_type: str = "",
    jurisdiction_id: str = "",
) -> Dict[str, Any]:
    allowed = {"dead_letter", "failed", "quarantined", "blocked", "needs_review"}
    st_list = [s for s in statuses if s in allowed]
    if not st_list:
        return {"ok": False, "error": "No valid statuses provided", "affected": 0}
    ph = ",".join("?" for _ in st_list)
    clauses = [f"status IN ({ph})"]
    params: List[Any] = [*st_list]
    if job_type and job_type != "all":
        clauses.append("job_type = ?")
        params.append(job_type)
    if jurisdiction_id and jurisdiction_id != "all":
        clauses.append("jurisdiction_id = ?")
        params.append(jurisdiction_id)

    conn = _rw_connect(db_path)
    try:
        cur = conn.execute(
            f"UPDATE agent_jobs SET status='queued', attempts=0, error_log='', updated_at=? WHERE {' AND '.join(clauses)}",
            [_utc_now(), *params],
        )
        conn.commit()
        return {"ok": True, "affected": int(cur.rowcount)}
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Allowlisted Command Builder & Background Task Runner
# ---------------------------------------------------------------------------

def build_task_command(
    task_id: str,
    params: Optional[Dict[str, Any]] = None,
    *,
    python_exe: Optional[str] = None,
    repo_root: Path = REPO_ROOT,
    db_path: Path = REPO_ROOT / "core_civic.db",
) -> Tuple[List[str], str]:
    """Builds a safe, allowlisted subprocess argv list + human-readable label."""
    p = params or {}
    py = python_exe or sys.executable
    db = str(db_path)

    if task_id == "init":
        return [py, "-m", "civicpulse.cli", "--db", db, "init"], "DB Schema Migrate (init)"

    if task_id == "watch":
        cmd = [py, "-m", "civicpulse.cli", "--db", db, "watch"]
        jur = str(p.get("jurisdiction") or "").strip()
        if jur and jur != "all":
            cmd += ["--jurisdiction", jur]
        cmd += ["--limit", str(_clamp_int(p.get("limit"), 25, 1, 200))]
        if p.get("force"):
            cmd.append("--force")
        return cmd, f"Watch Portals ({jur or 'all'})"

    if task_id == "work":
        cmd = [py, "-m", "civicpulse.cli", "--db", db, "work"]
        dt = str(p.get("doc_type") or "minutes").strip().lower()
        if dt in ("minutes", "agenda"):
            cmd += ["--doc-type", dt]
        jur = str(p.get("jurisdiction") or "").strip()
        if jur and jur != "all":
            cmd += ["--jurisdiction", jur]
        cmd += ["--limit", str(_clamp_int(p.get("limit"), 10, 1, 200))]
        if p.get("fetch_only"):
            cmd.append("--fetch-only")
        if p.get("requeue_skipped"):
            cmd.append("--requeue-skipped")
        return cmd, f"Run Worker ({dt}, limit={_clamp_int(p.get('limit'), 10, 1, 200)})"

    if task_id == "sync_rosters":
        cmd = [py, "-m", "civicpulse.cli", "--db", db, "sync-rosters"]
        jur = str(p.get("jurisdiction") or "").strip()
        if jur and jur != "all":
            cmd += ["--jurisdiction", jur]
        if p.get("dry_run"):
            cmd.append("--dry-run")
        if p.get("force"):
            cmd.append("--force")
        if p.get("deactivate_missing"):
            cmd.append("--deactivate-missing")
        return cmd, f"Sync Rosters ({jur or 'all'}{' dry-run' if p.get('dry_run') else ''})"

    if task_id == "normalize_db":
        cmd = [py, str(repo_root / "scripts" / "normalize_db.py"), "--db", db]
        if p.get("apply", True):
            cmd.append("--apply")
        return cmd, "Normalize DB"

    if task_id == "calibrate_qa":
        cmd = [py, str(repo_root / "scripts" / "calibrate_qa_trust.py"), "--db", db]
        if p.get("apply", True):
            cmd.append("--apply")
        return cmd, "Calibrate QA Trust"

    if task_id == "reconcile_qa":
        cmd = [py, str(repo_root / "scripts" / "reconcile_qa.py"), "--db", db]
        if p.get("apply"):
            cmd.append("--apply")
        if p.get("requeue_flagged"):
            cmd.append("--requeue-flagged")
        return cmd, f"Reconcile QA ({'apply' if p.get('apply') else 'dry-run'})"

    if task_id == "export":
        cmd = [py, "-m", "civicpulse.cli", "--db", db, "export"]
        if p.get("no_backup"):
            cmd.append("--no-backup")
        return cmd, "Export Static JSON (public/data)"

    if task_id == "export_enhancements":
        return [
            py, "-m", "civicpulse.pipeline.export_enhancements",
            "--db", db, "--public-dir", str(repo_root / "public"),
        ], "Export Enhancements (RSS/Formula/Chunks)"

    if task_id == "validate_exports":
        return [
            py, str(repo_root / "scripts" / "validate_exports.py"),
            "--data-dir", str(repo_root / "public" / "data"),
            "--allow-missing-optional",
        ], "Validate Exports"

    if task_id == "verify_ui":
        return [py, str(repo_root / "scripts" / "verify_consolidated_ui.py")], "Verify Consolidated UI"

    if task_id == "recalculate_impact":
        return [py, "-m", "civicpulse.cli", "--db", db, "maintain", "recalculate-impact"], "Recalculate Impact Scores"

    if task_id == "backup":
        return [py, "-m", "civicpulse.cli", "--db", db, "maintain", "backup"], "Backup Database"

    if task_id == "pytest":
        return [py, "-m", "pytest", "-q"], "Run Test Suite (pytest)"

    if task_id == "run_daily":
        cmd = [
            "powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
            "-File", str(repo_root / "scripts" / "run_daily.ps1"),
            "-WorkLimit", str(_clamp_int(p.get("work_limit"), 10, 1, 200)),
        ]
        if p.get("skip_watch"):
            cmd.append("-SkipWatch")
        if p.get("skip_work"):
            cmd.append("-SkipWork")
        if p.get("deploy_direct"):
            cmd.append("-DeployDirect")
        elif p.get("push"):
            cmd.append("-Push")
        flags = []
        if p.get("skip_watch"):
            flags.append("SkipWatch")
        if p.get("skip_work"):
            flags.append("SkipWork")
        if p.get("deploy_direct"):
            flags.append("DeployDirect")
        elif p.get("push"):
            flags.append("Push")
        suffix = f" ({', '.join(flags)})" if flags else ""
        return cmd, f"Daily Pipeline run_daily.ps1{suffix}"

    if task_id == "swarm_parity":
        cmd = [py, "-m", "civicpulse.cli", "--db", db, "swarm", "--parity"]
        cmd += ["--limit", str(_clamp_int(p.get("limit"), 5, 1, 50))]
        cmd += ["--max-llm", str(_clamp_int(p.get("max_llm"), 1, 1, 4))]
        profile = "desktop" if p.get("profile") == "desktop" else "laptop"
        cmd += ["--profile", profile]
        if p.get("dry_run"):
            cmd.append("--dry-run")
        return cmd, f"Swarm Parity Self-Heal ({profile}{' dry-run' if p.get('dry_run') else ''})"

    if task_id == "swarm_sync_intake":
        cmd = [py, "-m", "civicpulse.cli", "--db", db, "swarm", "--sync-intake"]
        cmd += ["--limit", str(_clamp_int(p.get("limit"), 5, 1, 50))]
        cmd += ["--max-llm", str(_clamp_int(p.get("max_llm"), 1, 1, 4))]
        profile = "desktop" if p.get("profile") == "desktop" else "laptop"
        cmd += ["--profile", profile]
        if p.get("dry_run"):
            cmd.append("--dry-run")
        return cmd, f"Swarm Sync D1 Intake ({'dry-run' if p.get('dry_run') else 'live'})"

    if task_id == "swarm_onboard":
        name = str(p.get("name") or "").strip()
        if not name:
            raise ValueError("Jurisdiction name is required for swarm_onboard")
        state = str(p.get("state") or "CO").strip().upper()[:2] or "CO"
        level = str(p.get("level") or "city").strip().lower()
        if level not in ("city", "county", "school_district"):
            level = "city"
        cmd = [
            py, "-m", "civicpulse.cli", "--db", db, "swarm",
            "--onboard", name, "--state", state, "--level", level,
            "--limit", str(_clamp_int(p.get("limit"), 5, 1, 50)),
            "--max-llm", str(_clamp_int(p.get("max_llm"), 1, 1, 4)),
            "--profile", "desktop" if p.get("profile") == "desktop" else "laptop",
        ]
        portal_url = str(p.get("portal_url") or "").strip()
        roster_url = str(p.get("roster_url") or "").strip()
        if portal_url:
            cmd += ["--portal-url", portal_url]
        if roster_url:
            cmd += ["--roster-url", roster_url]
        if p.get("dry_run"):
            cmd.append("--dry-run")
        return cmd, f"Swarm Onboard: {name} ({state}, {level})"

    if task_id == "triage_failures":
        cmd = [
            py, "-m", "civicpulse.pipeline.failure_triage",
            "--db", db,
            "--parity", str(repo_root / "public" / "data" / "parity_report.json"),
            "--out", str(repo_root / "build" / "last_triage_report.json"),
            "--max-dead-letter", str(_clamp_int(p.get("max_dead_letter"), 10, 1, 50)),
        ]
        if p.get("dry_run"):
            cmd.append("--dry-run")
        return cmd, f"Triage Failures -> Swarm Queue ({'dry-run' if p.get('dry_run') else 'enqueue'})"

    if task_id == "vote_repair_judge":
        cmd = [
            py, "-m", "civicpulse.agents.vote_repair_judge",
            "--db", db,
            "--limit", str(_clamp_int(p.get("limit"), 10, 1, 100)),
        ]
        jur = str(p.get("jurisdiction") or "").strip()
        if jur and jur != "all":
            cmd += ["--jurisdiction", jur]
        model = str(p.get("model") or "").strip()
        if model and all(ch.isalnum() or ch in ".:-_" for ch in model):
            cmd += ["--model", model]
        if p.get("dry_run"):
            cmd.append("--dry-run")
        return cmd, f"QA Vote Repair Judge (limit={_clamp_int(p.get('limit'), 10, 1, 100)}{' dry-run' if p.get('dry_run') else ''})"

    if task_id == "ocr_empty_pdfs":
        cmd = [
            py, "-m", "civicpulse.pipeline.pdf_vision",
            "--db", db,
            "--limit", str(_clamp_int(p.get("limit"), 5, 1, 50)),
        ]
        if p.get("dry_run"):
            cmd.append("--dry-run")
        return cmd, f"OCR Scanned PDFs (limit={_clamp_int(p.get('limit'), 5, 1, 50)}{' dry-run' if p.get('dry_run') else ''})"

    if task_id == "agenda_briefings":
        cmd = [
            py, "-m", "civicpulse.pipeline.scale_agenda_previews",
            "--db", db,
            "--out", str(repo_root / "public" / "data" / "agenda_previews.json"),
            "--max-fetch", str(_clamp_int(p.get("max_fetch"), 15, 1, 50)),
        ]
        if p.get("fetch_missing", True):
            cmd.append("--fetch-missing")
        if p.get("use_ollama", True):
            cmd.append("--use-ollama")
        return cmd, "Generate Evaluator-Gated Agenda Briefings"

    if task_id == "eval_contract":
        return [
            py, "-m", "pytest",
            str(repo_root / "evals" / "test_extraction_quality.py"),
            "-k", "test_extraction_contract or test_ground_truth_tallies",
            "-v",
        ], "Run Extraction Contract & Tally Evals (Local Ollama)"

    if task_id == "eval_faithfulness":
        return [
            py, "-m", "pytest",
            str(repo_root / "evals" / "test_extraction_quality.py"),
            "-k", "test_extraction_faithfulness",
            "-v",
        ], "Run DeepEval Faithfulness Judge (Gemini)"

    if task_id == "eval_sample_golden":
        return [
            py, str(repo_root / "evals" / "sample_golden.py"),
            "--all-jurisdictions", "--limit", "20",
        ], "Sample Multi-City Golden Eval Candidates"

    if task_id == "health_check":
        cmd = [
            py, "-m", "civicpulse.pipeline.health_monitor",
            "--db", db,
            "--data-dir", str(repo_root / "public" / "data"),
            "--out", str(repo_root / "public" / "data" / "health_status.json"),
        ]
        if p.get("notify"):
            cmd.append("--notify")
        return cmd, "Run Health Check & Heartbeat"

    if task_id == "build_css":
        cmd = [py, str(repo_root / "scripts" / "build_frontend_css.py"), "--build"]
        if p.get("swap"):
            cmd.append("--swap")
        return cmd, "Compile Static Tailwind CSS (No Node)"

    if task_id == "run_agent":
        comp = str(p.get("component") or "all").strip().lower()
        if comp not in ("roster", "spatial", "adapter", "votes", "briefing", "all"):
            raise ValueError(f"Invalid agent component: {comp}")
        cmd = [
            py, "-m", "civicpulse.cli", "--db", db, "agent",
            "--component", comp,
            "--limit", str(_clamp_int(p.get("limit"), 5, 1, 50)),
        ]
        profile = str(p.get("profile") or "").strip().lower()
        if profile in ("laptop", "desktop"):
            cmd += ["--profile", profile]
        if p.get("only_gaps"):
            cmd.append("--only-gaps")
        if p.get("dry_run"):
            cmd.append("--dry-run")
        return cmd, f"Agent: {comp} ({'dry-run' if p.get('dry_run') else 'live'})"

    raise ValueError(f"Unknown task_id: {task_id}")


class TaskRunner:
    """Thread-safe local subprocess manager with live log buffering and kill support."""

    def __init__(self, repo_root: Path = REPO_ROOT, max_history: int = 40, max_lines: int = 500) -> None:
        self.repo_root = repo_root
        self.max_history = max_history
        self.max_lines = max_lines
        self._lock = threading.Lock()
        self._tasks: Dict[str, Dict[str, Any]] = {}
        self._order: List[str] = []
        self._procs: Dict[str, subprocess.Popen[str]] = {}
        self._logs: Dict[str, Deque[str]] = {}

    def start(self, task_id: str, params: Optional[Dict[str, Any]] = None, *, db_path: Path) -> Dict[str, Any]:
        argv, label = build_task_command(task_id, params, repo_root=self.repo_root, db_path=db_path)
        run_id = uuid.uuid4().hex[:10]
        now = _utc_now()
        t_start = time.monotonic()

        log_buf: Deque[str] = deque(maxlen=self.max_lines)
        log_buf.append(f"[{now}] $ {' '.join(argv)}")

        try:
            proc = subprocess.Popen(
                argv,
                cwd=str(self.repo_root),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
                encoding="utf-8",
                errors="replace",
            )
        except Exception as exc:
            entry = {
                "run_id": run_id,
                "task_id": task_id,
                "label": label,
                "argv": argv,
                "status": "failed",
                "exit_code": -1,
                "started_at": now,
                "finished_at": _utc_now(),
                "elapsed_sec": 0.0,
                "pid": None,
            }
            log_buf.append(f"[ERROR] Failed to launch: {exc}")
            with self._lock:
                self._tasks[run_id] = entry
                self._logs[run_id] = log_buf
                self._order.insert(0, run_id)
                self._trim_locked()
            return self._serialize(run_id)

        entry = {
            "run_id": run_id,
            "task_id": task_id,
            "label": label,
            "argv": argv,
            "status": "running",
            "exit_code": None,
            "started_at": now,
            "finished_at": "",
            "elapsed_sec": 0.0,
            "_t_start": t_start,
            "pid": proc.pid,
        }
        with self._lock:
            self._tasks[run_id] = entry
            self._procs[run_id] = proc
            self._logs[run_id] = log_buf
            self._order.insert(0, run_id)
            self._trim_locked()

        t = threading.Thread(target=self._watch, args=(run_id, proc, log_buf), daemon=True)
        t.start()
        return self._serialize(run_id)

    def _watch(self, run_id: str, proc: subprocess.Popen[str], log_buf: Deque[str]) -> None:
        try:
            if proc.stdout is not None:
                for line in proc.stdout:
                    log_buf.append(line.rstrip("\r\n"))
        except Exception as exc:
            log_buf.append(f"[STREAM ERROR] {exc}")
        rc = proc.wait()
        with self._lock:
            entry = self._tasks.get(run_id)
            if entry:
                if entry["status"] != "stopped":
                    entry["status"] = "completed" if rc == 0 else "failed"
                entry["exit_code"] = rc
                entry["finished_at"] = _utc_now()
                entry["elapsed_sec"] = round(time.monotonic() - entry.get("_t_start", time.monotonic()), 2)
            self._procs.pop(run_id, None)

    def stop(self, run_id: str) -> Dict[str, Any]:
        with self._lock:
            proc = self._procs.get(run_id)
            entry = self._tasks.get(run_id)
            if not entry:
                return {"ok": False, "error": "Unknown run_id"}
            if proc is None:
                return {"ok": False, "error": "Task is not running"}
            entry["status"] = "stopped"
            buf = self._logs.get(run_id)
            if buf is not None:
                buf.append(f"[{_utc_now()}] [OPS] Stop requested by operator.")
        try:
            proc.terminate()
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        return {"ok": True, "run_id": run_id}

    def clear_finished(self) -> int:
        with self._lock:
            keep = []
            removed = 0
            for rid in self._order:
                if self._tasks.get(rid, {}).get("status") == "running":
                    keep.append(rid)
                else:
                    self._tasks.pop(rid, None)
                    self._logs.pop(rid, None)
                    removed += 1
            self._order = keep
            return removed

    def list_runs(self, include_logs: bool = False) -> List[Dict[str, Any]]:
        with self._lock:
            return [self._serialize_locked(rid, include_logs=include_logs) for rid in self._order]

    def get_run(self, run_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            if run_id not in self._tasks:
                return None
            return self._serialize_locked(run_id, include_logs=True)

    def _serialize(self, run_id: str, include_logs: bool = True) -> Dict[str, Any]:
        with self._lock:
            return self._serialize_locked(run_id, include_logs=include_logs)

    def _serialize_locked(self, run_id: str, include_logs: bool = False) -> Dict[str, Any]:
        e = self._tasks[run_id]
        elapsed = (
            round(time.monotonic() - e.get("_t_start", time.monotonic()), 2)
            if e["status"] == "running"
            else e.get("elapsed_sec", 0.0)
        )
        out = {
            "run_id": e["run_id"],
            "task_id": e["task_id"],
            "label": e["label"],
            "status": e["status"],
            "exit_code": e["exit_code"],
            "started_at": e["started_at"],
            "finished_at": e["finished_at"],
            "elapsed_sec": elapsed,
            "pid": e["pid"],
            "line_count": len(self._logs.get(run_id, ())),
        }
        if include_logs:
            out["logs"] = list(self._logs.get(run_id, ()))
        return out

    def _trim_locked(self) -> None:
        while len(self._order) > self.max_history:
            oldest = self._order[-1]
            if self._tasks.get(oldest, {}).get("status") == "running":
                break
            self._order.pop()
            self._tasks.pop(oldest, None)
            self._logs.pop(oldest, None)
