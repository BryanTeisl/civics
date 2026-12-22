"""Local-only CivicPulse Admin, Ingestion & Agent Swarm Ops Console.

Strictly for local operator visibility and administration (lives in scripts/,
never deployed to public/).
Features:
- Swarm management: launch onboarding DAGs, parity self-heal, intake sync,
  component agents, and manage agent_jobs (requeue, approve, dismiss, delete)
- Ingestion administration: per-jurisdiction health & quick Watch/Work actions,
  filterable documents queue explorer (requeue, skip, fix malformed doc_type, delete)
- Daily admin task runner: allowlisted one-click runners for run_daily.ps1, watch,
  work, sync-rosters, normalize, QA, export, validate, backup, and pytest with
  live log streaming and stop/kill support
- Persistent UI state (open <details> dropdowns, active tab, auto-refresh toggle)
- Live ON/OFF control panel & test-request simulator for scripts/ops_poller.py
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import urllib.parse
import urllib.request
import webbrowser
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import ops_admin  # noqa: E402

BUILD_DIR = REPO_ROOT / "build"
CONTROL_PATH = BUILD_DIR / "ops_control.json"
POLLER_STATE_PATH = BUILD_DIR / "ops_poller_state.json"
PENDING_SIM_PATH = BUILD_DIR / "ops_simulated_intake.json"
DEFAULT_DB = REPO_ROOT / "core_civic.db"
DEFAULT_PARITY = REPO_ROOT / "public" / "data" / "parity_report.json"
DEFAULT_PROPOSALS = REPO_ROOT / "proposals"

DEFAULT_CONTROL: Dict[str, Any] = {
    "enabled": False,
    "poll_interval_sec": 60,
    "intake_url": "",
    "intake_token": "",
    "github_repo": "BryanTeisl/civics",
    "github_label": "coverage-request",
    "poll_github_issues": False,
    "poll_queued_agent_jobs": True,
    "auto_trigger_swarms": True,
    "auto_export_after_swarm": False,
    "profile": "desktop",
    "max_jobs_per_cycle": 3,
}

SWARM_DEFINITIONS: List[Dict[str, Any]] = [
    {
        "id": "discovery_onboarding",
        "name": "Discovery & Onboarding Swarm",
        "description": "Portal vendor triage, municipal GIS ward/district polygons, and election-safe council rosters.",
        "agents": [
            {
                "id": "adapter_agent",
                "name": "Adapter Health & Triage Agent",
                "job_types": ["agent_adapter", "adapter", "adapter_triage"],
                "worker_names": ["adapter_agent", "agent_adapter"],
                "role": "Detects broken portals (403/404/500), classifies vendors, and writes config proposals.",
            },
            {
                "id": "spatial_agent",
                "name": "Spatial GIS Agent",
                "job_types": ["agent_spatial", "spatial", "spatial_boundaries"],
                "worker_names": ["spatial_agent", "agent_spatial", "sync_council_districts"],
                "role": "Crawls municipal service_roots & ArcGIS layers, normalizes wards, merges boundaries.geojson.",
            },
            {
                "id": "roster_agent",
                "name": "Roster & Bio Agent",
                "job_types": ["agent_roster", "roster", "roster_sync"],
                "worker_names": ["roster_agent", "agent_roster", "roster_sync"],
                "role": "Extracts council rosters with synthetic-name guards and election-safe diffs.",
            },
        ],
    },
    {
        "id": "extraction_synthesis",
        "name": "Extraction & Synthesis Swarm",
        "description": "Minutes parsing, roll-call vote extraction, plain-English agenda previews, and bill diffs.",
        "agents": [
            {
                "id": "vote_agent",
                "name": "Minutes & Roll-Call Vote Agent",
                "job_types": ["agent_votes", "votes", "minutes_worker", "votes_and_impact"],
                "worker_names": ["minutes_worker", "vote_agent", "agent_votes", "worker"],
                "role": "Extracts legislative actions and roll-call votes with JSON salvage & roster matching.",
            },
            {
                "id": "briefing_agent",
                "name": "Before-the-Vote & Lifecycle Agent",
                "job_types": ["agent_briefing", "briefing", "before_the_vote", "agenda_previews"],
                "worker_names": ["briefing_agent", "agent_briefing"],
                "role": "Produces 60-day plain-English agenda previews and 1st-vs-2nd reading diffs.",
            },
        ],
    },
    {
        "id": "qa_gatekeeper",
        "name": "Quality & Gatekeeper Swarm",
        "description": "Deterministic anti-hallucination validation, dual-layer parity auditing, and quarantine gating.",
        "agents": [
            {
                "id": "evaluator",
                "name": "QA Evaluator Agent",
                "job_types": ["evaluator", "agent_eval", "qa_eval"],
                "worker_names": ["evaluator", "qa_evaluator", "swarm_orchestrator"],
                "role": "Grades outputs (deterministic assertions + targeted LLM judge) before approval.",
            },
            {
                "id": "parity_gate",
                "name": "Dual-Layer Parity & Quarantine Gate",
                "job_types": ["parity_audit", "dual_checklist", "lifecycles_and_distribution", "agent_parity_gate"],
                "worker_names": ["parity_audit", "run_daily", "quarantine_gate"],
                "role": "Blocks critical failures from public/ and emits typed gap tickets into agent_jobs.",
            },
        ],
    },
]


def _load_json_safe(path: Path, default: Dict[str, Any]) -> Dict[str, Any]:
    if not path.exists():
        return dict(default)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        out = dict(default)
        if isinstance(raw, dict):
            out.update(raw)
        return out
    except Exception:
        return dict(default)


def _save_control(updates: Dict[str, Any]) -> Dict[str, Any]:
    BUILD_DIR.mkdir(parents=True, exist_ok=True)
    ctrl = _load_json_safe(CONTROL_PATH, DEFAULT_CONTROL)
    for k in DEFAULT_CONTROL:
        if k in updates:
            ctrl[k] = updates[k]
    ctrl["poll_interval_sec"] = max(10, int(ctrl.get("poll_interval_sec") or 60))
    ctrl["max_jobs_per_cycle"] = max(1, int(ctrl.get("max_jobs_per_cycle") or 3))
    CONTROL_PATH.write_text(json.dumps(ctrl, indent=2) + "\n", encoding="utf-8")
    return ctrl


def _queue_simulated_request(place_name: str, portal_url: str = "") -> Dict[str, Any]:
    BUILD_DIR.mkdir(parents=True, exist_ok=True)
    slug = "".join(ch if ch.isalnum() else "_" for ch in place_name.lower()).strip("_") or "test_city"
    item = {
        "request_key": f"sim:{slug}:{int(datetime.now(timezone.utc).timestamp())}",
        "source": "ops_console_simulation",
        "jurisdiction_id": f"ocd-division/country:us/state:co/place:{slug}",
        "jurisdiction_name": place_name.strip(),
        "portal_url": portal_url.strip(),
    }
    existing: List[Dict[str, Any]] = []
    if PENDING_SIM_PATH.exists():
        try:
            existing = json.loads(PENDING_SIM_PATH.read_text(encoding="utf-8"))
        except Exception:
            existing = []
    existing.append(item)
    PENDING_SIM_PATH.write_text(json.dumps(existing, indent=2) + "\n", encoding="utf-8")
    return item


def _ro_connect(db_path: Path) -> Optional[sqlite3.Connection]:
    if not db_path.exists():
        return None
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=3.0)
    conn.row_factory = sqlite3.Row
    return conn


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone() is not None


def _table_cols(conn: sqlite3.Connection, name: str) -> set[str]:
    if not _table_exists(conn, name):
        return set()
    return {r["name"] for r in conn.execute(f"PRAGMA table_info({name})").fetchall()}


def _probe_ollama() -> Dict[str, Any]:
    try:
        req = urllib.request.Request("http://127.0.0.1:11434/api/ps", method="GET")
        with urllib.request.urlopen(req, timeout=1.2) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            models = data.get("models") or []
            return {
                "reachable": True,
                "active_models": [
                    {"name": m.get("name"), "size": m.get("size", 0), "size_vram": m.get("size_vram", 0)}
                    for m in models
                ],
            }
    except Exception as exc:
        return {"reachable": False, "active_models": [], "detail": str(exc)[:120]}


def _load_parity(parity_path: Path) -> Dict[str, Any]:
    if not parity_path.exists():
        return {"present": False, "jurisdictions": [], "summary": {}}
    try:
        raw = json.loads(parity_path.read_text(encoding="utf-8"))
    except Exception as exc:
        return {"present": False, "error": str(exc), "jurisdictions": [], "summary": {}}

    dual = raw.get("dual_layer") or {}
    rows: List[Dict[str, Any]] = []
    open_gaps = 0
    critical_fails = 0
    passed_gate = 0

    for jid, info in sorted(dual.items()):
        gate = info.get("internal_gate") or {}
        comps = gate.get("components") or {}
        gate_ok = bool(gate.get("passed", True))
        if gate_ok:
            passed_gate += 1
        comp_summary: Dict[str, Dict[str, str]] = {}
        jur_issues = []
        for cname, cval in comps.items():
            if not isinstance(cval, dict):
                continue
            st = str(cval.get("status", "unknown"))
            sev = str(cval.get("severity", "info"))
            det = str(cval.get("detail", ""))
            comp_summary[cname] = {"status": st, "severity": sev, "detail": det}
            if st not in ("pass", "exempt"):
                open_gaps += 1
                jur_issues.append({"component": cname, "status": st, "severity": sev, "detail": det})
                if sev == "critical":
                    critical_fails += 1
        rows.append({
            "jurisdiction_id": jid,
            "slug": jid.split(":")[-1],
            "name": info.get("name") or jid.split(":")[-1].replace("_", " ").title(),
            "gate_passed": gate_ok,
            "components": comp_summary,
            "issues": jur_issues,
        })

    return {
        "present": True,
        "generated_at": raw.get("generated_at") or datetime.fromtimestamp(
            parity_path.stat().st_mtime, tz=timezone.utc
        ).isoformat(),
        "summary": {
            "total_active": len(rows),
            "internal_gate_passed": passed_gate,
            "critical_failures": critical_fails,
            "open_gap_tickets": open_gaps,
        },
        "jurisdictions": rows,
    }


def _scan_proposals(proposals_dir: Path) -> List[Dict[str, Any]]:
    if not proposals_dir.exists():
        return []
    items = []
    for p in sorted(proposals_dir.rglob("*.json"), key=lambda x: x.stat().st_mtime, reverse=True):
        try:
            stat = p.stat()
            entry: Dict[str, Any] = {
                "path": str(p.relative_to(REPO_ROOT)) if p.is_relative_to(REPO_ROOT) else str(p),
                "size_bytes": stat.st_size,
                "modified_at": datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat(),
            }
            if stat.st_size <= 65536:
                try:
                    data = json.loads(p.read_text(encoding="utf-8"))
                    if isinstance(data, dict) and data.get("kind") == "onboarding_first_look":
                        entry["kind"] = "onboarding_first_look"
                        entry["jurisdiction_id"] = data.get("jurisdiction_id", "")
                        entry["name"] = data.get("name", p.stem)
                        entry["readiness"] = data.get("readiness", "needs_operator_action")
                        entry["blockers"] = data.get("blockers") or []
                        entry["findings"] = data.get("findings") or {}
                        entry["operator_actions"] = data.get("operator_actions") or []
                        entry["suggested_commands"] = data.get("suggested_commands") or []
                except Exception:
                    pass
            items.append(entry)
        except Exception:
            pass
    return items[:50]


def collect_snapshot(
    db_path: Path = DEFAULT_DB,
    parity_path: Path = DEFAULT_PARITY,
    proposals_dir: Path = DEFAULT_PROPOSALS,
    stall_threshold_sec: float = 45.0,
    runner: Optional[ops_admin.TaskRunner] = None,
) -> Dict[str, Any]:
    now = datetime.now(timezone.utc)
    ollama = _probe_ollama()
    parity = _load_parity(parity_path)
    proposals = _scan_proposals(proposals_dir)
    poller_control = _load_json_safe(CONTROL_PATH, DEFAULT_CONTROL)
    poller_state = _load_json_safe(
        POLLER_STATE_PATH,
        {"status": "NOT_RUNNING", "last_summary": "Start scripts/start_ops_console.bat or scripts/ops_poller.py", "recent_events": []},
    )
    poller_alive = False
    if poller_state.get("updated_at"):
        try:
            upd = datetime.fromisoformat(poller_state["updated_at"])
            age = (now - upd).total_seconds()
            poller_alive = age <= max(120, int(poller_control.get("poll_interval_sec", 60)) * 2.5)
        except Exception:
            pass
    poller_state["daemon_alive"] = poller_alive

    db_summary: Dict[str, Any] = {
        "present": db_path.exists(),
        "jurisdictions": {},
        "documents_minutes": {},
        "documents_agenda": {},
        "documents_malformed": 0,
        "events_qa": {},
        "total_events": 0,
        "total_votes": 0,
        "active_entities": 0,
    }
    heartbeats: List[Dict[str, Any]] = []
    all_jobs: List[Dict[str, Any]] = []
    workflows: Dict[str, List[Dict[str, Any]]] = {}

    conn = _ro_connect(db_path)
    if conn is not None:
        try:
            if _table_exists(conn, "jurisdictions"):
                db_summary["jurisdictions"] = dict(
                    conn.execute("SELECT status, COUNT(*) FROM jurisdictions GROUP BY status").fetchall()
                )
            if _table_exists(conn, "documents"):
                db_summary["documents_minutes"] = dict(
                    conn.execute(
                        "SELECT status, COUNT(*) FROM documents WHERE LOWER(doc_type)='minutes' GROUP BY status"
                    ).fetchall()
                )
                db_summary["documents_agenda"] = dict(
                    conn.execute(
                        "SELECT status, COUNT(*) FROM documents WHERE LOWER(doc_type)='agenda' GROUP BY status"
                    ).fetchall()
                )
                db_summary["documents_malformed"] = int(
                    conn.execute(
                        "SELECT COUNT(*) FROM documents WHERE LOWER(COALESCE(doc_type,'')) NOT IN ('minutes','agenda')"
                    ).fetchone()[0]
                )
            if _table_exists(conn, "events"):
                ev_cols = _table_cols(conn, "events")
                db_summary["total_events"] = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
                if "qa_status" in ev_cols:
                    db_summary["events_qa"] = dict(
                        conn.execute(
                            "SELECT COALESCE(qa_status, 'ungraded'), COUNT(*) FROM events GROUP BY COALESCE(qa_status, 'ungraded')"
                        ).fetchall()
                    )
            if _table_exists(conn, "entity_actions"):
                db_summary["total_votes"] = conn.execute("SELECT COUNT(*) FROM entity_actions").fetchone()[0]
            if _table_exists(conn, "entities"):
                ent_cols = _table_cols(conn, "entities")
                if "active" in ent_cols:
                    db_summary["active_entities"] = conn.execute("SELECT COUNT(*) FROM entities WHERE active = 1").fetchone()[0]
                else:
                    db_summary["active_entities"] = conn.execute("SELECT COUNT(*) FROM entities").fetchone()[0]

            if _table_exists(conn, "worker_heartbeats"):
                for r in conn.execute("SELECT * FROM worker_heartbeats ORDER BY last_heartbeat_at DESC").fetchall():
                    rd = dict(r)
                    age_sec, elapsed_sec = 0.0, 0.0
                    try:
                        age_sec = max(0.0, (now - datetime.fromisoformat(rd["last_heartbeat_at"])).total_seconds())
                    except Exception:
                        pass
                    try:
                        elapsed_sec = max(0.0, (now - datetime.fromisoformat(rd["started_at"])).total_seconds())
                    except Exception:
                        pass
                    stalled = rd.get("status") == "running" and age_sec > stall_threshold_sec
                    heartbeats.append({
                        "worker_name": rd.get("worker_name", "unknown"),
                        "status": "STALLED" if stalled else str(rd.get("status", "unknown")).upper(),
                        "stage": rd.get("stage", ""),
                        "detail": rd.get("detail", ""),
                        "current_idx": rd.get("current_idx", 0),
                        "total_items": rd.get("total_items", 0),
                        "elapsed_sec": round(elapsed_sec, 1),
                        "heartbeat_age_sec": round(age_sec, 1),
                        "last_heartbeat_at": rd.get("last_heartbeat_at", ""),
                    })

            if _table_exists(conn, "agent_jobs"):
                jcols = _table_cols(conn, "agent_jobs")
                order_col = "updated_at" if "updated_at" in jcols else ("job_id" if "job_id" in jcols else "rowid")
                for r in conn.execute(f"SELECT * FROM agent_jobs ORDER BY {order_col} DESC LIMIT 250").fetchall():
                    rd = dict(r)
                    job_obj = {
                        "job_id": rd.get("job_id") or rd.get("id"),
                        "job_type": str(rd.get("job_type") or rd.get("component") or "unknown"),
                        "jurisdiction_id": str(rd.get("jurisdiction_id") or ""),
                        "jurisdiction_slug": str(rd.get("jurisdiction_id") or "").split(":")[-1],
                        "target_ref": str(rd.get("target_ref") or ""),
                        "status": str(rd.get("status") or "unknown").lower(),
                        "priority_score": rd.get("priority_score"),
                        "attempts": rd.get("attempts", 0),
                        "workflow_id": rd.get("workflow_id") or "",
                        "error_log": str(rd.get("error_log") or rd.get("last_error") or "")[:240],
                        "updated_at": str(rd.get("updated_at") or rd.get("created_at") or ""),
                    }
                    all_jobs.append(job_obj)
                    if job_obj["workflow_id"]:
                        workflows.setdefault(job_obj["workflow_id"], []).append(job_obj)
        finally:
            conn.close()

    hb_by_worker = {h["worker_name"].lower(): h for h in heartbeats}
    swarms_out: List[Dict[str, Any]] = []

    for swarm_def in SWARM_DEFINITIONS:
        agent_cards = []
        swarm_counts = {"running": 0, "stalled": 0, "degraded": 0, "queued": 0, "ok": 0}
        for adef in swarm_def["agents"]:
            jtypes = {t.lower() for t in adef["job_types"]}
            wnames = {w.lower() for w in adef["worker_names"]}
            agent_jobs = [j for j in all_jobs if j["job_type"].lower() in jtypes]
            status_counts: Dict[str, int] = {}
            for j in agent_jobs:
                status_counts[j["status"]] = status_counts.get(j["status"], 0) + 1

            active_hb = next((hb_by_worker[w] for w in wnames if w in hb_by_worker), None)
            if active_hb and active_hb["status"] == "STALLED":
                overall = "STALLED"; swarm_counts["stalled"] += 1
            elif (active_hb and active_hb["status"] == "RUNNING") or status_counts.get("running", 0) > 0:
                overall = "RUNNING"; swarm_counts["running"] += 1
            elif status_counts.get("dead_letter", 0) > 0 or status_counts.get("quarantined", 0) > 0:
                overall = "DEGRADED"; swarm_counts["degraded"] += 1
            elif status_counts.get("queued", 0) > 0 or status_counts.get("requeued", 0) > 0:
                overall = "QUEUED"; swarm_counts["queued"] += 1
            elif adef["id"] == "parity_gate" and parity.get("present"):
                overall = "DEGRADED" if parity["summary"].get("critical_failures", 0) > 0 else "OK"
                swarm_counts["degraded" if overall == "DEGRADED" else "ok"] += 1
            elif status_counts.get("approved", 0) > 0 or (active_hb and active_hb["status"] in ("COMPLETED", "DONE")):
                overall = "OK"; swarm_counts["ok"] += 1
            else:
                overall = "IDLE"; swarm_counts["ok"] += 1

            extra_metric = ""
            if adef["id"] == "vote_agent":
                pend = db_summary["documents_minutes"].get("pending", 0)
                proc = db_summary["documents_minutes"].get("processed", 0)
                extra_metric = f"Minutes queue: {pend} pending / {proc} processed"
            elif adef["id"] == "parity_gate" and parity.get("present"):
                ps = parity["summary"]
                extra_metric = f"{ps.get('internal_gate_passed', 0)}/{ps.get('total_active', 0)} promoted | {ps.get('open_gap_tickets', 0)} non-critical gaps"

            agent_cards.append({
                "id": adef["id"],
                "name": adef["name"],
                "role": adef["role"],
                "status": overall,
                "extra_metric": extra_metric,
                "heartbeat": active_hb,
                "job_counts": status_counts,
                "total_jobs": len(agent_jobs),
                "recent_jobs": agent_jobs[:10],
            })

        swarm_status = (
            "STALLED" if swarm_counts["stalled"]
            else "RUNNING" if swarm_counts["running"]
            else "DEGRADED" if swarm_counts["degraded"]
            else "QUEUED" if swarm_counts["queued"]
            else "HEALTHY"
        )
        swarms_out.append({
            "id": swarm_def["id"],
            "name": swarm_def["name"],
            "description": swarm_def["description"],
            "status": swarm_status,
            "agents": agent_cards,
        })

    workflow_runs = [
        {
            "workflow_id": wid,
            "total": len(wjobs),
            "approved": sum(1 for x in wjobs if x["status"] == "approved"),
            "running": sum(1 for x in wjobs if x["status"] == "running"),
            "queued": sum(1 for x in wjobs if x["status"] == "queued"),
            "failed_or_dl": sum(1 for x in wjobs if x["status"] in ("dead_letter", "quarantined", "failed", "blocked")),
        }
        for wid, wjobs in sorted(workflows.items())
    ]

    active_runs = [r for r in (runner.list_runs() if runner else []) if r["status"] == "running"]

    return {
        "generated_at": now.isoformat(),
        "ollama": ollama,
        "db": db_summary,
        "parity": parity,
        "proposals": proposals,
        "heartbeats": heartbeats,
        "swarms": swarms_out,
        "workflow_runs": workflow_runs,
        "poller": {"control": poller_control, "state": poller_state},
        "running_tasks": len(active_runs),
    }


HTML_PAGE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>CivicPulse Local Admin &amp; Swarm Ops Console</title>
<style>
  :root {
    --bg: #0b1020;
    --panel: #131a2e;
    --panel-2: #19223c;
    --border: #273356;
    --text: #e6ecff;
    --muted: #93a2c7;
    --green: #22c55e;
    --amber: #f59e0b;
    --red: #ef4444;
    --blue: #38bdf8;
    --purple: #a78bfa;
    --slate: #64748b;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Inter, sans-serif;
    background: var(--bg);
    color: var(--text);
    line-height: 1.45;
  }
  header {
    position: sticky; top: 0; z-index: 20;
    background: rgba(11, 16, 32, 0.96);
    backdrop-filter: blur(8px);
    border-bottom: 1px solid var(--border);
    padding: 12px 24px;
    display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 12px;
  }
  .brand { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
  .brand h1 { margin: 0; font-size: 17px; letter-spacing: 0.2px; }
  .local-pill {
    font-size: 11px; font-weight: 700; text-transform: uppercase;
    padding: 3px 8px; border-radius: 999px;
    background: rgba(56, 189, 248, 0.14); color: var(--blue); border: 1px solid rgba(56, 189, 248, 0.35);
  }
  .controls { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
  button {
    background: var(--panel-2); color: var(--text); border: 1px solid var(--border);
    border-radius: 8px; padding: 6px 11px; font-size: 12px; cursor: pointer; font-weight: 600;
  }
  button:hover { border-color: var(--blue); }
  button:disabled { opacity: 0.5; cursor: not-allowed; }
  button.btn-sm { padding: 4px 8px; font-size: 11px; border-radius: 6px; }
  button.btn-on { background: rgba(34, 197, 94, 0.16); border-color: rgba(34, 197, 94, 0.5); color: #4ade80; }
  button.btn-off { background: rgba(100, 116, 139, 0.16); border-color: rgba(100, 116, 139, 0.45); color: #cbd5e1; }
  button.btn-primary { background: rgba(56, 189, 248, 0.16); border-color: rgba(56, 189, 248, 0.5); color: #7dd3fc; }
  button.btn-warn { background: rgba(245, 158, 11, 0.16); border-color: rgba(245, 158, 11, 0.5); color: #fcd34d; }
  button.btn-danger { background: rgba(239, 68, 68, 0.16); border-color: rgba(239, 68, 68, 0.5); color: #fca5a5; }
  button.btn-good { background: rgba(34, 197, 94, 0.16); border-color: rgba(34, 197, 94, 0.5); color: #86efac; }
  a.link { color: var(--blue); text-decoration: none; font-size: 11px; }
  a.link:hover { text-decoration: underline; }
  .muted { color: var(--muted); font-size: 12px; }
  main { max-width: 1540px; margin: 0 auto; padding: 18px 24px 56px; }
  .kpis {
    display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
    gap: 12px; margin-bottom: 18px;
  }
  .kpi {
    background: var(--panel); border: 1px solid var(--border); border-radius: 12px; padding: 13px 16px; min-width: 0;
  }
  .kpi-label { font-size: 11px; text-transform: uppercase; letter-spacing: 0.6px; color: var(--muted); }
  .kpi-val { font-size: 22px; font-weight: 700; margin: 4px 0 2px; overflow: hidden; text-overflow: ellipsis; }
  .kpi-sub { font-size: 12px; color: var(--muted); }
  .tabs { display: flex; gap: 6px; flex-wrap: wrap; margin-bottom: 16px; border-bottom: 1px solid var(--border); padding-bottom: 10px; }
  .tab { background: transparent; border: 1px solid transparent; color: var(--muted); font-size: 13px; padding: 7px 13px; }
  .tab.active { background: var(--panel-2); border-color: var(--border); color: var(--text); }
  .swarm-card {
    background: var(--panel); border: 1px solid var(--border); border-radius: 14px;
    padding: 16px 18px; margin-bottom: 16px; min-width: 0; overflow: hidden;
  }
  .swarm-head {
    display: flex; justify-content: space-between; align-items: flex-start; gap: 12px;
    margin-bottom: 12px; flex-wrap: wrap;
  }
  .swarm-title { margin: 0; font-size: 15.5px; }
  .agent-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(min(100%, 380px), 1fr));
    gap: 14px;
  }
  .action-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(min(100%, 300px), 1fr));
    gap: 12px;
  }
  .action-card {
    background: var(--panel-2); border: 1px solid var(--border); border-radius: 11px; padding: 14px;
    display: flex; flex-direction: column; gap: 8px; justify-content: space-between;
  }
  .action-card h3 { margin: 0; font-size: 13.5px; }
  .agent-card {
    background: var(--panel-2); border: 1px solid var(--border); border-radius: 11px; padding: 14px;
    display: flex; flex-direction: column; gap: 10px; min-width: 0; overflow: hidden;
  }
  .agent-top { display: flex; justify-content: space-between; align-items: flex-start; gap: 10px; }
  .agent-name { font-weight: 700; font-size: 14px; }
  .badge {
    display: inline-block;
    font-size: 10.5px; font-weight: 700; padding: 3px 8px; border-radius: 999px;
    text-transform: uppercase; letter-spacing: 0.4px; white-space: nowrap;
  }
  .st-RUNNING, .st-POLLING, .st-TRIGGERING_SWARM {
    background: rgba(34, 197, 94, 0.18); color: var(--green); border: 1px solid rgba(34, 197, 94, 0.5);
    animation: pulse 1.6s infinite;
  }
  .st-OK, .st-HEALTHY, .st-PASS, .st-APPROVED, .st-COMPLETED, .st-DONE, .st-ACTIVE, .st-ENABLED, .st-PROCESSED {
    background: rgba(34, 197, 94, 0.13); color: #4ade80; border: 1px solid rgba(34, 197, 94, 0.35);
  }
  .st-QUEUED, .st-WARN, .st-REQUEUED, .st-EVAL_PENDING, .st-QUARANTINED, .st-PAUSED, .st-PENDING, .st-NEEDS_REVIEW {
    background: rgba(245, 158, 11, 0.14); color: #fbbf24; border: 1px solid rgba(245, 158, 11, 0.42);
  }
  .st-DEGRADED, .st-STALLED, .st-FAIL, .st-FAILED, .st-DEAD_LETTER, .st-ERROR, .st-BLOCKED {
    background: rgba(239, 68, 68, 0.16); color: #f87171; border: 1px solid rgba(239, 68, 68, 0.45);
  }
  .st-IDLE, .st-EXEMPT, .st-DISABLED, .st-NOT_RUNNING, .st-STOPPED, .st-SKIPPED, .st-UNKNOWN {
    background: rgba(100, 116, 139, 0.18); color: #cbd5e1; border: 1px solid rgba(100, 116, 139, 0.38);
  }
  @keyframes pulse { 0%,100% { opacity: 1; } 50% { opacity: 0.55; } }
  .hb-box {
    background: rgba(11, 16, 32, 0.65); border: 1px solid var(--border); border-radius: 8px;
    padding: 8px 10px; font-size: 12px; overflow-wrap: anywhere;
  }
  .bar-bg { height: 6px; background: #0b1020; border-radius: 999px; overflow: hidden; margin-top: 6px; }
  .bar-fill { height: 100%; background: var(--blue); transition: width 0.3s ease; }
  .chips { display: flex; flex-wrap: wrap; gap: 6px; }
  .chip {
    font-size: 11px; padding: 3px 8px; border-radius: 6px;
    background: rgba(11, 16, 32, 0.65); border: 1px solid var(--border); color: var(--muted);
  }
  .chip strong { color: var(--text); }
  .toolbar { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; margin-bottom: 10px; }
  .toolbar input[type="text"], .toolbar input[type="number"], .toolbar select {
    width: auto; min-width: 120px; padding: 6px 9px; font-size: 12px;
  }
  details { font-size: 12px; min-width: 0; }
  summary { cursor: pointer; color: var(--blue); font-weight: 600; user-select: none; }
  .table-wrap {
    width: 100%; overflow-x: auto; margin-top: 8px;
    border: 1px solid var(--border); border-radius: 8px; background: rgba(11, 16, 32, 0.45);
  }
  table { width: 100%; border-collapse: collapse; font-size: 12px; }
  th, td {
    text-align: left; padding: 7px 9px; border-bottom: 1px solid var(--border);
    vertical-align: top;
  }
  tbody tr:last-child td { border-bottom: none; }
  th { color: var(--muted); font-weight: 600; font-size: 11px; text-transform: uppercase; white-space: nowrap; }
  .col-id { white-space: nowrap; color: var(--muted); }
  .col-target { white-space: nowrap; max-width: 180px; overflow: hidden; text-overflow: ellipsis; }
  .col-status { white-space: nowrap; }
  .col-tries { white-space: nowrap; text-align: center; }
  .err {
    color: #fca5a5; font-family: ui-monospace, Consolas, monospace; font-size: 11px;
    overflow-wrap: anywhere; word-break: break-word; max-width: 340px;
  }
  .log-box {
    background: #060913; border: 1px solid var(--border); border-radius: 10px;
    padding: 12px; font-family: ui-monospace, Consolas, "Courier New", monospace;
    font-size: 11.5px; line-height: 1.5; color: #dbeafe;
    max-height: 360px; overflow: auto; white-space: pre-wrap; word-break: break-word;
  }
  .form-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 10px; margin-top: 10px; }
  label.field { display: flex; flex-direction: column; gap: 4px; font-size: 12px; color: var(--muted); }
  input[type="text"], input[type="number"], select {
    background: #0b1020; color: var(--text); border: 1px solid var(--border);
    border-radius: 8px; padding: 7px 9px; font-size: 12.5px; width: 100%;
  }
  .check-row { display: inline-flex; align-items: center; gap: 6px; font-size: 12px; color: var(--text); cursor: pointer; }
  .row-actions { display: flex; gap: 4px; flex-wrap: nowrap; }
  .toast {
    position: fixed; bottom: 18px; right: 20px; z-index: 60;
    background: #19223c; border: 1px solid var(--blue); color: var(--text);
    padding: 10px 14px; border-radius: 10px; font-size: 12.5px; box-shadow: 0 12px 30px rgba(0,0,0,0.45);
  }
  .hidden { display: none; }
</style>
</head>
<body>
<header>
  <div class="brand">
    <h1>CivicPulse Admin &amp; Swarm Ops Console</h1>
    <span class="local-pill">Local Only</span>
    <span id="poller-pill" class="badge st-DISABLED">Poller: OFF</span>
    <button id="active-tasks-pill" class="btn-primary hidden" style="border-radius:999px;padding:3px 10px;">0 tasks running</button>
  </div>
  <div class="controls">
    <span id="last-updated" class="muted">Loading...</span>
    <button id="toggle-poller" class="btn-off">Auto-Poller: OFF</button>
    <button id="toggle-poll">Auto-Refresh: ON (3s)</button>
    <button id="refresh-now">Refresh</button>
    <button id="copy-md">Copy Markdown</button>
  </div>
</header>

<main>
  <section id="kpis" class="kpis"></section>

  <div class="tabs">
    <button class="tab" data-tab="swarms">Swarms &amp; Agents</button>
    <button class="tab" data-tab="ingestion">Ingestion Admin</button>
    <button class="tab" data-tab="admin">Daily Admin &amp; Runner</button>
    <button class="tab" data-tab="parity">Parity Matrix</button>
    <button class="tab" data-tab="automation">Auto-Polling &amp; Intake</button>
    <button class="tab" data-tab="heartbeats">Heartbeats &amp; Proposals</button>
  </div>

  <section id="view-swarms"></section>
  <section id="view-ingestion" class="hidden"></section>
  <section id="view-admin" class="hidden"></section>
  <section id="view-parity" class="hidden"></section>
  <section id="view-automation" class="hidden"></section>
  <section id="view-heartbeats" class="hidden"></section>
</main>

<div id="toast" class="toast hidden"></div>

<script>
const STORAGE_KEY = "civicpulse_ops_ui_v3";
let uiState = loadUiState();
let lastSnapshot = null;
let systemInfo = { active_jurisdictions: [] };
let automationFormBound = false;
let swarmControlsBound = false;
let ingestionBound = false;
let adminBound = false;
let selectedRunId = null;
let selectedDocIds = new Set();
let selectedJobIds = new Set();
let toastTimer = null;

function loadUiState() {
  try {
    const raw = JSON.parse(localStorage.getItem(STORAGE_KEY) || "{}");
    return {
      activeTab: raw.activeTab || "swarms",
      autoPoll: raw.autoPoll !== undefined ? Boolean(raw.autoPoll) : true,
      openDetails: (raw.openDetails && typeof raw.openDetails === "object") ? raw.openDetails : {},
    };
  } catch (_) {
    return { activeTab: "swarms", autoPoll: true, openDetails: {} };
  }
}
function saveUiState() {
  try { localStorage.setItem(STORAGE_KEY, JSON.stringify(uiState)); } catch (_) {}
}
function isDetailsOpen(key) { return Boolean(uiState.openDetails[key]); }

document.addEventListener("toggle", (e) => {
  const el = e.target;
  if (el && el.tagName === "DETAILS" && el.dataset.persistKey) {
    uiState.openDetails[el.dataset.persistKey] = Boolean(el.open);
    saveUiState();
  }
}, true);

function showToast(msg, isErr = false) {
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.style.borderColor = isErr ? "#ef4444" : "#38bdf8";
  el.classList.remove("hidden");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.add("hidden"), 3200);
}

function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, c => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
  }[c]));
}

function fmtSec(sec) {
  const n = Number(sec || 0);
  if (n < 60) return `${n.toFixed(1)}s`;
  return `${Math.floor(n / 60)}m ${(n % 60).toFixed(0)}s`;
}

function fmtLocalTime(isoStr) {
  if (!isoStr || isoStr === "never") return isoStr || "never";
  const d = new Date(isoStr);
  if (Number.isNaN(d.getTime())) return String(isoStr);
  return d.toLocaleString(undefined, {
    month: "short",
    day: "numeric",
    hour: "numeric",
    minute: "2-digit",
    second: "2-digit",
    timeZoneName: "short",
  });
}

async function getJson(url) {
  const r = await fetch(url, { cache: "no-store" });
  return r.json();
}

async function postJson(url, body) {
  const r = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body || {}),
  });
  return r.json();
}

function applyActiveTab() {
  document.querySelectorAll(".tab").forEach(b => {
    b.classList.toggle("active", b.dataset.tab === uiState.activeTab);
  });
  ["swarms", "ingestion", "admin", "parity", "automation", "heartbeats"].forEach(id => {
    document.getElementById("view-" + id).classList.toggle("hidden", id !== uiState.activeTab);
  });
  if (uiState.activeTab === "ingestion") loadIngestion();
  if (uiState.activeTab === "swarms") loadAgentJobs();
  if (uiState.activeTab === "admin") loadTaskRuns();
}

function jurOptionsHtml(includeAll = true) {
  const list = systemInfo.active_jurisdictions || [];
  let h = includeAll ? `<option value="all">All Active Jurisdictions</option>` : "";
  for (const j of list) {
    h += `<option value="${esc(j.ocd_division_id)}">${esc(j.name)} (${esc(j.adapter_type || "n/a")})</option>`;
  }
  return h;
}

async function launchTask(taskId, params = {}, jumpToAdmin = false) {
  try {
    const res = await postJson("/api/tasks/run", { task_id: taskId, params });
    if (!res.ok) {
      showToast(res.error || "Failed to launch task", true);
      return null;
    }
    selectedRunId = res.run.run_id;
    showToast(`Started: ${res.run.label}`);
    if (jumpToAdmin) {
      uiState.activeTab = "admin";
      saveUiState();
      applyActiveTab();
    } else {
      loadTaskRuns();
    }
    return res.run;
  } catch (e) {
    showToast("Task launch error: " + e.message, true);
    return null;
  }
}

function renderHeaderPoller(d) {
  const ctrl = d.poller?.control || {};
  const pst = d.poller?.state || {};
  const pill = document.getElementById("poller-pill");
  const btn = document.getElementById("toggle-poller");
  const enabled = Boolean(ctrl.enabled);
  const alive = Boolean(pst.daemon_alive);

  if (enabled && alive) {
    pill.textContent = `Poller: ${pst.status || "ACTIVE"}`;
    pill.className = `badge st-${(pst.status || "ACTIVE").toUpperCase()}`;
  } else if (enabled && !alive) {
    pill.textContent = "Poller: ON (Daemon Stopped)";
    pill.className = "badge st-WARN";
  } else {
    pill.textContent = "Poller: OFF";
    pill.className = "badge st-DISABLED";
  }
  btn.textContent = enabled ? "Auto-Poller: ON" : "Auto-Poller: OFF";
  btn.className = enabled ? "btn-on" : "btn-off";

  const rtPill = document.getElementById("active-tasks-pill");
  const running = Number(d.running_tasks || 0);
  if (running > 0) {
    rtPill.classList.remove("hidden");
    rtPill.textContent = `${running} task${running > 1 ? "s" : ""} running — view logs`;
  } else {
    rtPill.classList.add("hidden");
  }
}

function renderKpis(d) {
  const ps = d.parity?.summary || {};
  const minQ = d.db?.documents_minutes || {};
  const agQ = d.db?.documents_agenda || {};
  const qa = d.db?.events_qa || {};
  const ollamaModels = d.ollama?.active_models || [];
  const ollamaText = !d.ollama?.reachable
    ? "Offline"
    : (ollamaModels.length ? ollamaModels.map(m => m.name).join(", ") : "Ready (Idle)");
  const stalledCount = (d.heartbeats || []).filter(h => h.status === "STALLED").length;
  const runningCount = (d.heartbeats || []).filter(h => h.status === "RUNNING").length;

  document.getElementById("kpis").innerHTML = `
    <div class="kpi">
      <div class="kpi-label">Active Gate Parity</div>
      <div class="kpi-val">${ps.internal_gate_passed ?? 0} / ${ps.total_active ?? (d.db?.jurisdictions?.active ?? 0)}</div>
      <div class="kpi-sub">${ps.critical_failures ?? 0} critical &bull; ${ps.open_gap_tickets ?? 0} open gaps</div>
    </div>
    <div class="kpi">
      <div class="kpi-label">Events &amp; QA Trust</div>
      <div class="kpi-val">${d.db?.total_events ?? 0}</div>
      <div class="kpi-sub">${qa.verified ?? 0} verified &bull; ${qa.needs_review ?? 0} needs_review &bull; ${d.db?.total_votes ?? 0} votes</div>
    </div>
    <div class="kpi">
      <div class="kpi-label">Minutes Queue</div>
      <div class="kpi-val">${minQ.pending ?? 0} pending</div>
      <div class="kpi-sub">${minQ.processed ?? 0} processed &bull; ${minQ.dead_letter ?? 0} dead-letter &bull; ${agQ.pending ?? 0} agendas</div>
    </div>
    <div class="kpi">
      <div class="kpi-label">Live Workers &amp; Tasks</div>
      <div class="kpi-val">${runningCount} active${stalledCount ? ` (${stalledCount} stalled)` : ""}</div>
      <div class="kpi-sub">${d.running_tasks ?? 0} runner task(s) &bull; ${d.db?.documents_malformed ?? 0} malformed docs</div>
    </div>
    <div class="kpi">
      <div class="kpi-label">Local Ollama Engine</div>
      <div class="kpi-val" style="font-size:17px;margin-top:8px;">${esc(ollamaText)}</div>
      <div class="kpi-sub">${d.ollama?.reachable ? "127.0.0.1:11434 reachable" : "Ollama server not running"}</div>
    </div>
  `;
}

// =========================================================================
// TAB 1: SWARMS & AGENTS (+ LAUNCH CONTROLS + JOB QUEUE MANAGER)
// =========================================================================
function ensureSwarmsShell() {
  if (swarmControlsBound) return;
  document.getElementById("view-swarms").innerHTML = `
    <div class="swarm-card">
      <div class="swarm-head">
        <div>
          <h2 class="swarm-title">Swarm Management Controls</h2>
          <div class="muted">Launch onboarding DAGs, parity self-healing, D1 intake sync, or single-component agents (runs in the live background runner).</div>
        </div>
      </div>
      <div class="action-grid">
        <div class="action-card">
          <div>
            <h3>Onboard New Jurisdiction DAG</h3>
            <div class="muted">scout &rarr; adapter &rarr; roster + spatial &rarr; parity_gate</div>
            <div class="form-grid" style="grid-template-columns:1fr 70px;">
              <input type="text" id="sw-onboard-name" placeholder="e.g. Loveland City Council" />
              <input type="text" id="sw-onboard-state" value="CO" maxlength="2" />
            </div>
            <div class="form-grid" style="grid-template-columns:1fr 1fr;margin-top:6px;">
              <select id="sw-onboard-level">
                <option value="city">city</option>
                <option value="county">county</option>
                <option value="school_district">school_district</option>
              </select>
              <select id="sw-onboard-profile">
                <option value="desktop">desktop</option>
                <option value="laptop">laptop (4GB VRAM)</option>
              </select>
            </div>
            <input type="text" id="sw-onboard-portal" placeholder="Optional portal URL" style="margin-top:6px;" />
            <input type="text" id="sw-onboard-roster" placeholder="Optional roster URL (Mayor / Council page)" style="margin-top:6px;" />
            <label class="check-row" style="margin-top:6px;"><input type="checkbox" id="sw-onboard-dry" checked /> Dry-run</label>
          </div>
          <button id="btn-sw-onboard" class="btn-primary">Launch Onboarding Swarm</button>
        </div>

        <div class="action-card">
          <div>
            <h3>Parity Self-Heal &amp; D1 Intake Sync</h3>
            <div class="muted">Audit dual-layer gaps and drain queued tickets or Cloudflare D1 citizen requests.</div>
            <div class="form-grid" style="grid-template-columns:1fr 80px;">
              <select id="sw-run-profile">
                <option value="laptop">laptop (max-llm=1)</option>
                <option value="desktop">desktop</option>
              </select>
              <input type="number" id="sw-run-limit" value="5" min="1" max="50" />
            </div>
            <label class="check-row" style="margin-top:6px;"><input type="checkbox" id="sw-run-dry" checked /> Dry-run</label>
          </div>
          <div style="display:flex;gap:8px;flex-wrap:wrap;">
            <button id="btn-sw-parity" class="btn-primary" style="flex:1;">Run Parity Swarm</button>
            <button id="btn-sw-intake" class="btn-good" style="flex:1;">Sync D1 Intake</button>
            <button id="btn-sw-triage" class="btn-warn" style="flex:1;">Triage Failures</button>
            <button id="btn-sw-repair" class="btn-primary" style="flex:1;">QA Vote Repair Judge</button>
          </div>
        </div>

        <div class="action-card">
          <div>
            <h3>Run Single Component Agent</h3>
            <div class="muted">Target one agent component directly with optional gap-only scope.</div>
            <div class="form-grid" style="grid-template-columns:1fr 80px;">
              <select id="sw-agent-comp">
                <option value="all">all</option>
                <option value="adapter">adapter</option>
                <option value="roster">roster</option>
                <option value="spatial">spatial</option>
                <option value="votes">votes</option>
                <option value="briefing">briefing</option>
              </select>
              <input type="number" id="sw-agent-limit" value="5" min="1" max="50" />
            </div>
            <div style="display:flex;gap:14px;margin-top:6px;">
              <label class="check-row"><input type="checkbox" id="sw-agent-gaps" checked /> Only gaps</label>
              <label class="check-row"><input type="checkbox" id="sw-agent-dry" checked /> Dry-run</label>
            </div>
          </div>
          <button id="btn-sw-agent" class="btn-primary">Run Component Agent</button>
        </div>
      </div>
    </div>

    <div id="swarms-cards-host"></div>

    <div class="swarm-card">
      <div class="swarm-head">
        <div>
          <h2 class="swarm-title">Agent Job Queue Manager (agent_jobs)</h2>
          <div class="muted" id="jobs-summary-text">Loading jobs...</div>
        </div>
        <div style="display:flex;gap:6px;flex-wrap:wrap;">
          <button id="btn-jobs-bulk-requeue" class="btn-warn btn-sm">Requeue All Failed / Dead-Letter</button>
          <button id="btn-jobs-refresh" class="btn-sm">Refresh Jobs</button>
        </div>
      </div>
      <div class="toolbar">
        <select id="jobs-filter-status">
          <option value="all">All Statuses</option>
          <option value="dead_letter">dead_letter</option>
          <option value="queued">queued</option>
          <option value="running">running</option>
          <option value="quarantined">quarantined</option>
          <option value="blocked">blocked</option>
          <option value="needs_review">needs_review</option>
          <option value="approved">approved</option>
        </select>
        <select id="jobs-filter-type"><option value="all">All Job Types</option></select>
        <input type="text" id="jobs-filter-search" placeholder="Search target / workflow / error..." style="min-width:220px;" />
        <button id="btn-jobs-sel-requeue" class="btn-primary btn-sm">Requeue Selected</button>
        <button id="btn-jobs-sel-approve" class="btn-good btn-sm">Approve Selected</button>
        <button id="btn-jobs-sel-delete" class="btn-danger btn-sm">Delete Selected</button>
      </div>
      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              <th style="width:32px;"><input type="checkbox" id="jobs-check-all" /></th>
              <th>ID</th><th>Type</th><th>Target / Workflow</th><th>Status</th>
              <th style="text-align:center;">Tries</th><th>Error</th><th>Actions</th>
            </tr>
          </thead>
          <tbody id="jobs-table-body"><tr><td colspan="8" class="muted">Loading...</td></tr></tbody>
        </table>
      </div>
    </div>
  `;

  document.getElementById("btn-sw-onboard").addEventListener("click", () => {
    const name = document.getElementById("sw-onboard-name").value.trim();
    if (!name) { showToast("Enter a jurisdiction name first.", true); return; }
    launchTask("swarm_onboard", {
      name,
      state: document.getElementById("sw-onboard-state").value.trim() || "CO",
      level: document.getElementById("sw-onboard-level").value,
      profile: document.getElementById("sw-onboard-profile").value,
      portal_url: document.getElementById("sw-onboard-portal").value.trim(),
      roster_url: document.getElementById("sw-onboard-roster").value.trim(),
      dry_run: document.getElementById("sw-onboard-dry").checked,
      max_llm: 1,
    }, true);
  });
  document.getElementById("btn-sw-parity").addEventListener("click", () => {
    launchTask("swarm_parity", {
      profile: document.getElementById("sw-run-profile").value,
      limit: Number(document.getElementById("sw-run-limit").value || 5),
      dry_run: document.getElementById("sw-run-dry").checked,
      max_llm: 1,
    }, true);
  });
  document.getElementById("btn-sw-intake").addEventListener("click", () => {
    launchTask("swarm_sync_intake", {
      profile: document.getElementById("sw-run-profile").value,
      limit: Number(document.getElementById("sw-run-limit").value || 5),
      dry_run: document.getElementById("sw-run-dry").checked,
      max_llm: 1,
    }, true);
  });
  document.getElementById("btn-sw-triage").addEventListener("click", () => {
    launchTask("triage_failures", {
      dry_run: document.getElementById("sw-run-dry").checked,
      max_dead_letter: 10,
    }, true);
  });
  document.getElementById("btn-sw-repair").addEventListener("click", () => {
    const prof = document.getElementById("sw-run-profile").value;
    launchTask("vote_repair_judge", {
      limit: Number(document.getElementById("sw-run-limit").value || 5),
      model: prof === "desktop" ? "qwen2.5:7b" : "qwen2.5:3b",
      dry_run: document.getElementById("sw-run-dry").checked,
    }, true);
  });
  document.getElementById("btn-sw-agent").addEventListener("click", () => {
    launchTask("run_agent", {
      component: document.getElementById("sw-agent-comp").value,
      limit: Number(document.getElementById("sw-agent-limit").value || 5),
      only_gaps: document.getElementById("sw-agent-gaps").checked,
      dry_run: document.getElementById("sw-agent-dry").checked,
    }, true);
  });

  ["jobs-filter-status", "jobs-filter-type"].forEach(id =>
    document.getElementById(id).addEventListener("change", loadAgentJobs)
  );
  document.getElementById("jobs-filter-search").addEventListener("keydown", (e) => {
    if (e.key === "Enter") loadAgentJobs();
  });
  document.getElementById("btn-jobs-refresh").addEventListener("click", loadAgentJobs);
  document.getElementById("jobs-check-all").addEventListener("change", (e) => {
    document.querySelectorAll(".job-row-chk").forEach(chk => {
      chk.checked = e.target.checked;
      const id = Number(chk.value);
      if (chk.checked) selectedJobIds.add(id); else selectedJobIds.delete(id);
    });
  });
  document.getElementById("btn-jobs-bulk-requeue").addEventListener("click", async () => {
    const res = await postJson("/api/jobs/bulk_requeue", {
      statuses: ["dead_letter", "failed", "quarantined", "blocked"],
      job_type: document.getElementById("jobs-filter-type").value,
    });
    showToast(`Requeued ${res.affected || 0} failed/dead-letter job(s).`);
    loadAgentJobs();
    refresh();
  });
  document.getElementById("btn-jobs-sel-requeue").addEventListener("click", () => actSelectedJobs("requeue"));
  document.getElementById("btn-jobs-sel-approve").addEventListener("click", () => actSelectedJobs("approve"));
  document.getElementById("btn-jobs-sel-delete").addEventListener("click", () => actSelectedJobs("delete"));

  swarmControlsBound = true;
}

async function actSelectedJobs(action, singleId = null) {
  const ids = singleId ? [singleId] : Array.from(selectedJobIds);
  if (!ids.length) { showToast("Select at least one job first.", true); return; }
  if (action === "delete" && !confirm(`Delete ${ids.length} agent job(s)?`)) return;
  const res = await postJson("/api/jobs/action", { job_ids: ids, action });
  if (!res.ok) { showToast(res.error || "Job action failed", true); return; }
  if (!singleId) selectedJobIds.clear();
  showToast(`${action}: updated ${res.affected} job(s).`);
  loadAgentJobs();
  refresh();
}

async function loadAgentJobs() {
  ensureSwarmsShell();
  const status = document.getElementById("jobs-filter-status").value;
  const jobType = document.getElementById("jobs-filter-type").value;
  const search = document.getElementById("jobs-filter-search").value.trim();
  const q = new URLSearchParams({ status, job_type: jobType, search, limit: "120" });
  const data = await getJson("/api/jobs?" + q.toString());

  const typeSel = document.getElementById("jobs-filter-type");
  const curType = typeSel.value;
  typeSel.innerHTML = `<option value="all">All Job Types</option>` +
    (data.job_types || []).map(t => `<option value="${esc(t)}"${t === curType ? " selected" : ""}>${esc(t)}</option>`).join("");

  const counts = Object.entries(data.counts_by_status || {}).map(([k, v]) => `${k}: ${v}`).join(" · ");
  document.getElementById("jobs-summary-text").textContent = `${data.total} matching job(s) (${counts || "empty"})`;

  const tbody = document.getElementById("jobs-table-body");
  tbody.innerHTML = (data.rows || []).map(j => {
    const chk = selectedJobIds.has(j.job_id) ? "checked" : "";
    return `
      <tr>
        <td><input type="checkbox" class="job-row-chk" value="${j.job_id}" ${chk} /></td>
        <td class="col-id">#${j.job_id}</td>
        <td><strong>${esc(j.job_type)}</strong></td>
        <td class="col-target" title="${esc(j.jurisdiction_id)} / ${esc(j.workflow_id || j.target_ref)}">
          ${esc(j.jurisdiction_slug || j.target_ref)}
          ${j.workflow_id ? `<div class="muted">${esc(j.workflow_id)}</div>` : ""}
        </td>
        <td class="col-status"><span class="badge st-${esc(j.status).toUpperCase()}">${esc(j.status)}</span></td>
        <td class="col-tries">${j.attempts ?? 0}/${j.max_attempts ?? 2}</td>
        <td class="err">${esc(j.error_log || "")}</td>
        <td>
          <div class="row-actions">
            <button class="btn-sm btn-primary" onclick="actSelectedJobs('requeue', ${j.job_id})">Requeue</button>
            <button class="btn-sm btn-good" onclick="actSelectedJobs('approve', ${j.job_id})">Approve</button>
            <button class="btn-sm btn-danger" onclick="actSelectedJobs('delete', ${j.job_id})">Del</button>
          </div>
        </td>
      </tr>
    `;
  }).join("") || `<tr><td colspan="8" class="muted">No matching agent jobs.</td></tr>`;

  tbody.querySelectorAll(".job-row-chk").forEach(chk => {
    chk.addEventListener("change", () => {
      const id = Number(chk.value);
      if (chk.checked) selectedJobIds.add(id); else selectedJobIds.delete(id);
    });
  });
}

function renderSwarms(d) {
  ensureSwarmsShell();
  let html = "";
  for (const sw of (d.swarms || [])) {
    const cards = (sw.agents || []).map(a => {
      const hb = a.heartbeat;
      let hbHtml = `<div class="muted">No active heartbeat recorded yet.</div>`;
      if (hb) {
        const pct = hb.total_items > 0 ? Math.min(100, Math.round((hb.current_idx / hb.total_items) * 100)) : 0;
        hbHtml = `
          <div class="hb-box">
            <div><strong>Stage:</strong> ${esc(hb.stage || "n/a")} &bull; <strong>Progress:</strong> ${hb.current_idx}/${hb.total_items}</div>
            <div class="muted">${esc(hb.detail || "")} &bull; Elapsed ${fmtSec(hb.elapsed_sec)} &bull; Heartbeat ${fmtSec(hb.heartbeat_age_sec)} ago</div>
            ${hb.total_items > 0 ? `<div class="bar-bg"><div class="bar-fill" style="width:${pct}%"></div></div>` : ""}
          </div>
        `;
      }
      const chips = Object.entries(a.job_counts || {}).map(([k, v]) =>
        `<span class="chip">${esc(k)}: <strong>${v}</strong></span>`
      ).join("") || `<span class="chip">jobs: <strong>0</strong></span>`;

      const jobRows = (a.recent_jobs || []).map(j => `
        <tr>
          <td class="col-id">#${esc(j.job_id)}</td>
          <td class="col-target" title="${esc(j.jurisdiction_id || j.target_ref)}">${esc(j.jurisdiction_slug || j.target_ref)}</td>
          <td class="col-status"><span class="badge st-${esc(j.status).toUpperCase()}">${esc(j.status)}</span></td>
          <td class="col-tries">${j.attempts ?? 0}</td>
          <td class="err">${esc(j.error_log || "")}</td>
        </tr>
      `).join("");

      const dKey = `agent:${a.id}:jobs`;
      return `
        <div class="agent-card">
          <div class="agent-top">
            <div style="min-width:0;">
              <div class="agent-name">${esc(a.name)}</div>
              <div class="muted">${esc(a.role)}</div>
            </div>
            <span class="badge st-${esc(a.status)}">${esc(a.status)}</span>
          </div>
          ${a.extra_metric ? `<div class="chip" style="align-self:flex-start;">${esc(a.extra_metric)}</div>` : ""}
          ${hbHtml}
          <div class="chips">${chips}</div>
          ${a.total_jobs > 0 ? `
            <details data-persist-key="${esc(dKey)}" ${isDetailsOpen(dKey) ? "open" : ""}>
              <summary>Recent Jobs (${a.recent_jobs.length} of ${a.total_jobs})</summary>
              <div class="table-wrap">
                <table>
                  <thead><tr><th>ID</th><th>Target</th><th>Status</th><th style="text-align:center;">Tries</th><th>Error</th></tr></thead>
                  <tbody>${jobRows}</tbody>
                </table>
              </div>
            </details>
          ` : ""}
        </div>
      `;
    }).join("");

    html += `
      <div class="swarm-card">
        <div class="swarm-head">
          <div>
            <h2 class="swarm-title">${esc(sw.name)}</h2>
            <div class="muted">${esc(sw.description)}</div>
          </div>
          <span class="badge st-${esc(sw.status)}">${esc(sw.status)}</span>
        </div>
        <div class="agent-grid">${cards}</div>
      </div>
    `;
  }

  if ((d.workflow_runs || []).length > 0) {
    const wrows = d.workflow_runs.map(w => `
      <tr>
        <td><strong>${esc(w.workflow_id)}</strong></td>
        <td>${w.approved}/${w.total}</td>
        <td>${w.queued}</td>
        <td>${w.running}</td>
        <td>${w.failed_or_dl}</td>
      </tr>
    `).join("");
    html += `
      <div class="swarm-card">
        <h2 class="swarm-title">Workflow DAG Runs (workflow_id)</h2>
        <div class="table-wrap">
          <table>
            <thead><tr><th>Workflow</th><th>Approved</th><th>Queued</th><th>Running</th><th>Failed / Dead-Letter</th></tr></thead>
            <tbody>${wrows}</tbody>
          </table>
        </div>
      </div>
    `;
  }
  document.getElementById("swarms-cards-host").innerHTML = html;
}

// =========================================================================
// TAB 2: INGESTION ADMIN & STATUS
// =========================================================================
function ensureIngestionShell() {
  if (ingestionBound) return;
  document.getElementById("view-ingestion").innerHTML = `
    <div id="ing-summary-cards" class="kpis"></div>

    <div class="swarm-card">
      <div class="swarm-head">
        <div>
          <h2 class="swarm-title">Per-Jurisdiction Ingestion Status</h2>
          <div class="muted">Active Colorado jurisdictions with live queue counts and quick Watch / Work triggers.</div>
        </div>
        <div style="display:flex;gap:8px;flex-wrap:wrap;">
          <button class="btn-primary btn-sm" onclick="launchTask('watch', {limit:25}, true)">Watch All Active</button>
          <button class="btn-good btn-sm" onclick="launchTask('work', {doc_type:'minutes', limit:10}, true)">Work 10 Minutes</button>
          <button class="btn-warn btn-sm" onclick="launchTask('ocr_empty_pdfs', {limit:5}, true)">OCR Scanned PDFs</button>
          <button class="btn-sm" onclick="loadIngestion()">Refresh Ingestion</button>
        </div>
      </div>
      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              <th>Jurisdiction</th><th>Adapter</th><th>Health</th><th>Reps</th>
              <th>Events (V/NR)</th><th>Minutes (P/Done/DL)</th><th>Agendas (P)</th><th>Other</th><th>Quick Actions</th>
            </tr>
          </thead>
          <tbody id="ing-jur-body"><tr><td colspan="9" class="muted">Loading...</td></tr></tbody>
        </table>
      </div>
    </div>

    <div class="swarm-card">
      <div class="swarm-head">
        <div>
          <h2 class="swarm-title">Document Queue Explorer &amp; Admin</h2>
          <div class="muted" id="ing-docs-summary">Filter, requeue, skip, delete, or fix malformed doc_type rows.</div>
        </div>
        <div style="display:flex;gap:6px;flex-wrap:wrap;">
          <button id="btn-ing-bulk-dl" class="btn-warn btn-sm">Requeue All Dead-Letter Minutes</button>
          <button id="btn-ing-search" class="btn-sm">Apply Filters</button>
        </div>
      </div>
      <div class="toolbar">
        <select id="ing-filter-status">
          <option value="all">All Statuses</option>
          <option value="pending" selected>pending</option>
          <option value="dead_letter">dead_letter</option>
          <option value="skipped">skipped</option>
          <option value="processed">processed</option>
        </select>
        <select id="ing-filter-type">
          <option value="all">All Types</option>
          <option value="minutes">minutes</option>
          <option value="agenda">agenda</option>
          <option value="malformed">malformed doc_type</option>
        </select>
        <select id="ing-filter-jur">${jurOptionsHtml(true)}</select>
        <input type="text" id="ing-filter-q" placeholder="Search title / URL / error..." style="min-width:210px;" />
      </div>
      <div class="toolbar">
        <button id="btn-doc-sel-requeue" class="btn-primary btn-sm">Requeue Selected</button>
        <button id="btn-doc-sel-skip" class="btn-sm">Skip Selected</button>
        <button id="btn-doc-sel-minutes" class="btn-good btn-sm">Set Type: minutes</button>
        <button id="btn-doc-sel-agenda" class="btn-good btn-sm">Set Type: agenda</button>
        <button id="btn-doc-sel-del" class="btn-danger btn-sm">Delete Selected</button>
      </div>
      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              <th style="width:32px;"><input type="checkbox" id="docs-check-all" /></th>
              <th>ID</th><th>Date</th><th>Jurisdiction</th><th>Type</th><th>Status</th>
              <th>Title / Source</th><th>Tries</th><th>Error</th><th>Actions</th>
            </tr>
          </thead>
          <tbody id="ing-docs-body"><tr><td colspan="10" class="muted">Loading...</td></tr></tbody>
        </table>
      </div>
    </div>
  `;

  ["ing-filter-status", "ing-filter-type", "ing-filter-jur"].forEach(id =>
    document.getElementById(id).addEventListener("change", loadIngestionDocs)
  );
  document.getElementById("ing-filter-q").addEventListener("keydown", (e) => {
    if (e.key === "Enter") loadIngestionDocs();
  });
  document.getElementById("btn-ing-search").addEventListener("click", loadIngestionDocs);
  document.getElementById("docs-check-all").addEventListener("change", (e) => {
    document.querySelectorAll(".doc-row-chk").forEach(chk => {
      chk.checked = e.target.checked;
      const id = Number(chk.value);
      if (chk.checked) selectedDocIds.add(id); else selectedDocIds.delete(id);
    });
  });
  document.getElementById("btn-ing-bulk-dl").addEventListener("click", async () => {
    const jur = document.getElementById("ing-filter-jur").value;
    const res = await postJson("/api/ingestion/bulk_requeue", {
      status: "dead_letter",
      doc_type: "minutes",
      jurisdiction_id: jur === "all" ? "" : jur,
    });
    showToast(`Requeued ${res.affected || 0} dead-letter minutes doc(s).`);
    loadIngestion();
    refresh();
  });
  document.getElementById("btn-doc-sel-requeue").addEventListener("click", () => actSelectedDocs("requeue"));
  document.getElementById("btn-doc-sel-skip").addEventListener("click", () => actSelectedDocs("skip"));
  document.getElementById("btn-doc-sel-minutes").addEventListener("click", () => actSelectedDocs("set_doc_type", null, "minutes"));
  document.getElementById("btn-doc-sel-agenda").addEventListener("click", () => actSelectedDocs("set_doc_type", null, "agenda"));
  document.getElementById("btn-doc-sel-del").addEventListener("click", () => actSelectedDocs("delete"));

  ingestionBound = true;
}

async function actSelectedDocs(action, singleId = null, newDocType = null) {
  const ids = singleId ? [singleId] : Array.from(selectedDocIds);
  if (!ids.length) { showToast("Select at least one document first.", true); return; }
  if (action === "delete" && !confirm(`Delete ${ids.length} document row(s) from SQLite?`)) return;
  const payload = { doc_ids: ids, action };
  if (newDocType) payload.new_doc_type = newDocType;
  const res = await postJson("/api/ingestion/documents/action", payload);
  if (!res.ok) { showToast(res.error || "Document action failed", true); return; }
  if (!singleId) selectedDocIds.clear();
  showToast(`${action}: updated ${res.affected} document(s).`);
  loadIngestion();
  refresh();
}

async function loadIngestion() {
  ensureIngestionShell();
  const jurSel = document.getElementById("ing-filter-jur");
  const prevJur = jurSel.value;
  jurSel.innerHTML = jurOptionsHtml(true);
  if (prevJur) jurSel.value = prevJur;

  const ov = await getJson("/api/ingestion/overview");
  const s = ov.summary || {};
  const min = s.minutes || {};
  const ag = s.agenda || {};
  const all = s.all || {};
  document.getElementById("ing-summary-cards").innerHTML = `
    <div class="kpi">
      <div class="kpi-label">Minutes Queue</div>
      <div class="kpi-val">${min.pending ?? 0} pending</div>
      <div class="kpi-sub">${min.processed ?? 0} processed &bull; ${min.dead_letter ?? 0} dead-letter &bull; ${min.skipped ?? 0} skipped</div>
    </div>
    <div class="kpi">
      <div class="kpi-label">Agenda Queue</div>
      <div class="kpi-val">${ag.pending ?? 0} pending</div>
      <div class="kpi-sub">${ag.skipped ?? 0} skipped &bull; ${ag.processed ?? 0} processed</div>
    </div>
    <div class="kpi">
      <div class="kpi-label">Dead-Letter Total</div>
      <div class="kpi-val" style="color:${(all.dead_letter ?? 0) > 0 ? '#f87171' : '#4ade80'};">${all.dead_letter ?? 0}</div>
      <div class="kpi-sub">Failed extraction attempts needing review</div>
    </div>
    <div class="kpi">
      <div class="kpi-label">Malformed doc_type</div>
      <div class="kpi-val" style="color:${(ov.malformed_count ?? 0) > 0 ? '#fbbf24' : '#4ade80'};">${ov.malformed_count ?? 0}</div>
      <div class="kpi-sub">Filter "malformed doc_type" below to clean up</div>
    </div>
  `;

  const jbody = document.getElementById("ing-jur-body");
  jbody.innerHTML = (ov.jurisdictions || []).map(j => {
    const hcls = (j.health_status === "healthy" || j.health_status === "ok") ? "PASS"
      : (j.health_status === "error" || j.health_status === "failing") ? "FAIL" : "IDLE";
    const evCls = j.events_total === 0 ? "color:#fbbf24;font-weight:700;" : "";
    return `
      <tr>
        <td><strong>${esc(j.name)}</strong><div class="muted">${esc(j.level)}</div></td>
        <td><span class="chip">${esc(j.adapter_type || "n/a")}</span></td>
        <td><span class="badge st-${hcls}" title="${esc(j.last_error)}">${esc(j.health_status || "unknown")}</span></td>
        <td>${j.active_reps}</td>
        <td style="${evCls}">${j.events_total} <span class="muted">(${j.events_verified}/${j.events_needs_review})</span></td>
        <td>${j.minutes_pending} / ${j.minutes_processed} / <span style="${j.minutes_dead_letter ? 'color:#f87171;font-weight:700;' : ''}">${j.minutes_dead_letter}</span></td>
        <td>${j.agenda_pending}</td>
        <td>${j.other_docs > 0 ? `<span style="color:#fbbf24;font-weight:700;">${j.other_docs}</span>` : "0"}</td>
        <td>
          <div class="row-actions">
            <button class="btn-sm btn-primary" onclick='launchTask("watch", {jurisdiction:${JSON.stringify(j.jurisdiction_id)}, limit:25, force:true}, true)'>Watch</button>
            <button class="btn-sm btn-good" onclick='launchTask("work", {jurisdiction:${JSON.stringify(j.jurisdiction_id)}, doc_type:"minutes", limit:5}, true)'>Work</button>
          </div>
        </td>
      </tr>
    `;
  }).join("") || `<tr><td colspan="9" class="muted">No active jurisdictions found.</td></tr>`;

  await loadIngestionDocs();
}

async function loadIngestionDocs() {
  ensureIngestionShell();
  const status = document.getElementById("ing-filter-status").value;
  const docType = document.getElementById("ing-filter-type").value;
  const jur = document.getElementById("ing-filter-jur").value;
  const search = document.getElementById("ing-filter-q").value.trim();
  const q = new URLSearchParams({
    status, doc_type: docType, jurisdiction_id: jur === "all" ? "" : jur, search, limit: "120",
  });
  const data = await getJson("/api/ingestion/documents?" + q.toString());
  document.getElementById("ing-docs-summary").textContent = `Showing ${(data.rows || []).length} of ${data.total} matching document(s).`;

  const tbody = document.getElementById("ing-docs-body");
  tbody.innerHTML = (data.rows || []).map(doc => {
    const isMalformed = doc.doc_type !== "minutes" && doc.doc_type !== "agenda";
    const chk = selectedDocIds.has(doc.doc_id) ? "checked" : "";
    return `
      <tr>
        <td><input type="checkbox" class="doc-row-chk" value="${doc.doc_id}" ${chk} /></td>
        <td class="col-id">#${doc.doc_id}</td>
        <td style="white-space:nowrap;">${esc(doc.meeting_date || "-")}</td>
        <td class="col-target">${esc(doc.jurisdiction_name || doc.jurisdiction_id)}</td>
        <td><span class="badge st-${isMalformed ? 'WARN' : 'IDLE'}">${esc(doc.doc_type)}</span></td>
        <td class="col-status"><span class="badge st-${esc(doc.status).toUpperCase()}">${esc(doc.status)}</span></td>
        <td style="max-width:260px;overflow-wrap:anywhere;">
          ${esc((doc.title || "(untitled)").slice(0, 90))}
          ${doc.source_url ? `<div><a class="link" href="${esc(doc.source_url)}" target="_blank" rel="noopener">source ↗</a></div>` : ""}
        </td>
        <td class="col-tries">${doc.retry_count ?? 0}</td>
        <td class="err">${esc((doc.error_message || "").slice(0, 140))}</td>
        <td>
          <div class="row-actions">
            <button class="btn-sm btn-primary" onclick="actSelectedDocs('requeue', ${doc.doc_id})">Requeue</button>
            <button class="btn-sm" onclick="actSelectedDocs('skip', ${doc.doc_id})">Skip</button>
            <button class="btn-sm btn-danger" onclick="actSelectedDocs('delete', ${doc.doc_id})">Del</button>
          </div>
        </td>
      </tr>
    `;
  }).join("") || `<tr><td colspan="10" class="muted">No matching documents.</td></tr>`;

  tbody.querySelectorAll(".doc-row-chk").forEach(chk => {
    chk.addEventListener("change", () => {
      const id = Number(chk.value);
      if (chk.checked) selectedDocIds.add(id); else selectedDocIds.delete(id);
    });
  });
}

// =========================================================================
// TAB 3: DAILY ADMIN & LIVE TASK RUNNER
// =========================================================================
function ensureAdminShell() {
  if (adminBound) return;
  document.getElementById("view-admin").innerHTML = `
    <div id="admin-sys-strip" class="swarm-card" style="padding:12px 18px;"></div>

    <div class="swarm-card">
      <div class="swarm-head">
        <div>
          <h2 class="swarm-title">Daily Admin Actions</h2>
          <div class="muted">All commands use an allowlisted Python/PowerShell registry — output streams live below.</div>
        </div>
      </div>

      <div class="action-grid">
        <div class="action-card">
          <div>
            <h3>Full Daily Pipeline (run_daily.ps1)</h3>
            <div class="muted">Backup &rarr; migrate &rarr; watch &rarr; work &rarr; normalize &rarr; QA &rarr; quarantine export &rarr; validate.</div>
            <div class="form-grid" style="grid-template-columns:1fr 1fr;">
              <label class="field">Work Limit <input type="number" id="adm-daily-limit" value="10" min="1" max="100" /></label>
            </div>
            <div style="display:flex;gap:12px;flex-wrap:wrap;margin-top:8px;">
              <label class="check-row"><input type="checkbox" id="adm-daily-skipwatch" /> SkipWatch</label>
              <label class="check-row"><input type="checkbox" id="adm-daily-skipwork" /> SkipWork</label>
              <label class="check-row"><input type="checkbox" id="adm-daily-push" /> Git Push</label>
              <label class="check-row"><input type="checkbox" id="adm-daily-direct" /> Deploy Direct (Wrangler)</label>
            </div>
          </div>
          <button class="btn-primary" id="btn-adm-daily">Run Daily Pipeline</button>
        </div>

        <div class="action-card">
          <div>
            <h3>Poll Portals &amp; Extract Worker</h3>
            <div class="muted">Run targeted <code>watch</code> or <code>work</code> against one or all jurisdictions.</div>
            <label class="field" style="margin-top:6px;">Jurisdiction <select id="adm-ww-jur">${jurOptionsHtml(true)}</select></label>
            <div class="form-grid" style="grid-template-columns:1fr 80px;">
              <select id="adm-ww-doctype">
                <option value="minutes">minutes</option>
                <option value="agenda">agenda</option>
              </select>
              <input type="number" id="adm-ww-limit" value="10" min="1" max="200" />
            </div>
            <div style="display:flex;gap:12px;margin-top:6px;">
              <label class="check-row"><input type="checkbox" id="adm-ww-force" /> Force watch</label>
              <label class="check-row"><input type="checkbox" id="adm-ww-fetchonly" /> Fetch-only</label>
            </div>
          </div>
          <div style="display:flex;gap:8px;">
            <button class="btn-primary" style="flex:1;" id="btn-adm-watch">Watch</button>
            <button class="btn-good" style="flex:1;" id="btn-adm-work">Work</button>
          </div>
        </div>

        <div class="action-card">
          <div>
            <h3>Rosters &amp; Data Quality</h3>
            <div class="muted">Sync council rosters, normalize topics/outcomes, and calibrate QA trust tiers.</div>
            <div style="display:flex;gap:12px;flex-wrap:wrap;margin-top:8px;">
              <label class="check-row"><input type="checkbox" id="adm-qa-dry" checked /> Dry-run where supported</label>
            </div>
          </div>
          <div style="display:flex;gap:6px;flex-wrap:wrap;">
            <button class="btn-sm btn-primary" id="btn-adm-rosters">Sync Rosters</button>
            <button class="btn-sm" onclick="launchTask('normalize_db', {apply:true})">Normalize DB</button>
            <button class="btn-sm" onclick="launchTask('calibrate_qa', {apply:true})">Calibrate QA</button>
            <button class="btn-sm" id="btn-adm-reconcile">Reconcile QA</button>
            <button class="btn-sm" onclick="launchTask('recalculate_impact', {})">Recalc Impact</button>
          </div>
        </div>

        <div class="action-card">
          <div>
            <h3>Export, Verify, Backup &amp; Tests</h3>
            <div class="muted">Rebuild static JSON/RSS feeds, validate schemas, check UI integrity, back up SQLite, or run pytest.</div>
          </div>
          <div style="display:flex;gap:6px;flex-wrap:wrap;">
            <button class="btn-sm btn-primary" onclick="launchTask('export', {no_backup:true})">Export JSON</button>
            <button class="btn-sm" onclick="launchTask('export_enhancements', {})">Export RSS/Formula</button>
            <button class="btn-sm btn-primary" onclick="launchTask('agenda_briefings', {fetch_missing:true, use_ollama:true})">Agenda Briefings</button>
            <button class="btn-sm btn-good" onclick="launchTask('validate_exports', {})">Validate Exports</button>
            <button class="btn-sm" onclick="launchTask('verify_ui', {})">Verify UI</button>
            <button class="btn-sm btn-good" onclick="launchTask('health_check', {notify:true})">Health &amp; Heartbeat</button>
            <button class="btn-sm" onclick="launchTask('build_css', {swap:true})">Build Static CSS</button>
            <button class="btn-sm" onclick="launchTask('init', {})">DB Migrate</button>
            <button class="btn-sm" onclick="launchTask('backup', {})">Backup DB</button>
            <button class="btn-sm btn-warn" onclick="launchTask('pytest', {})">Run pytest</button>
          </div>
        </div>

        <div class="action-card">
          <div>
            <h3>AI Evals &amp; Regression Gate (evals/)</h3>
            <div class="muted" id="adm-evals-summary">Run golden-dataset contract, tally, and faithfulness benchmarks before changing prompts/models.</div>
          </div>
          <div style="display:flex;gap:6px;flex-wrap:wrap;">
            <button class="btn-sm btn-primary" onclick="launchTask('eval_contract', {})">Run Contract &amp; Tally Evals</button>
            <button class="btn-sm btn-good" onclick="launchTask('eval_faithfulness', {})">Run Faithfulness Judge</button>
            <button class="btn-sm" onclick="launchTask('eval_sample_golden', {})">Sample Candidates</button>
          </div>
        </div>
      </div>
    </div>

    <div class="swarm-card">
      <div class="swarm-head">
        <div>
          <h2 class="swarm-title">Live Task Runner &amp; Logs</h2>
          <div class="muted" id="runner-status-sub">Select a run below to inspect live stdout/stderr output.</div>
        </div>
        <div style="display:flex;gap:8px;">
          <button id="btn-run-stop" class="btn-danger btn-sm hidden">Stop Selected</button>
          <button id="btn-run-copy" class="btn-primary btn-sm">Copy Logs</button>
          <button id="btn-run-clear" class="btn-sm">Clear Finished</button>
          <button id="btn-run-refresh" class="btn-sm">Refresh Logs</button>
        </div>
      </div>
      <div style="display:grid;grid-template-columns:minmax(240px, 340px) 1fr;gap:14px;">
        <div class="table-wrap" style="margin-top:0;max-height:360px;overflow-y:auto;">
          <table>
            <thead><tr><th>Run</th><th>Status</th><th>Time</th></tr></thead>
            <tbody id="runner-list-body"><tr><td colspan="3" class="muted">No tasks run yet in this session.</td></tr></tbody>
          </table>
        </div>
        <div id="runner-log-box" class="log-box">Click any action button above to run a command and stream its live output here.</div>
      </div>
    </div>
  `;

  document.getElementById("btn-adm-daily").addEventListener("click", () => {
    launchTask("run_daily", {
      work_limit: Number(document.getElementById("adm-daily-limit").value || 10),
      skip_watch: document.getElementById("adm-daily-skipwatch").checked,
      skip_work: document.getElementById("adm-daily-skipwork").checked,
      push: document.getElementById("adm-daily-push").checked,
      deploy_direct: document.getElementById("adm-daily-direct").checked,
    });
  });
  document.getElementById("btn-adm-watch").addEventListener("click", () => {
    launchTask("watch", {
      jurisdiction: document.getElementById("adm-ww-jur").value,
      limit: Number(document.getElementById("adm-ww-limit").value || 25),
      force: document.getElementById("adm-ww-force").checked,
    });
  });
  document.getElementById("btn-adm-work").addEventListener("click", () => {
    launchTask("work", {
      jurisdiction: document.getElementById("adm-ww-jur").value,
      doc_type: document.getElementById("adm-ww-doctype").value,
      limit: Number(document.getElementById("adm-ww-limit").value || 10),
      fetch_only: document.getElementById("adm-ww-fetchonly").checked,
    });
  });
  document.getElementById("btn-adm-rosters").addEventListener("click", () => {
    launchTask("sync_rosters", {
      jurisdiction: document.getElementById("adm-ww-jur").value,
      dry_run: document.getElementById("adm-qa-dry").checked,
    });
  });
  document.getElementById("btn-adm-reconcile").addEventListener("click", () => {
    launchTask("reconcile_qa", { apply: !document.getElementById("adm-qa-dry").checked });
  });
  document.getElementById("btn-run-stop").addEventListener("click", async () => {
    if (!selectedRunId) return;
    await postJson("/api/tasks/stop", { run_id: selectedRunId });
    showToast("Stop signal sent.");
    loadTaskRuns();
  });
  document.getElementById("btn-run-copy").addEventListener("click", async () => {
    const txt = document.getElementById("runner-log-box")?.textContent || "";
    if (!txt) return;
    try {
      await navigator.clipboard.writeText(txt);
      const btn = document.getElementById("btn-run-copy");
      btn.textContent = "Copied!";
      showToast("Logs copied to clipboard.");
      setTimeout(() => { btn.textContent = "Copy Logs"; }, 1500);
    } catch (e) {
      showToast("Copy failed: " + e.message, true);
    }
  });
  document.getElementById("btn-run-clear").addEventListener("click", async () => {
    await postJson("/api/tasks/clear", {});
    loadTaskRuns();
  });
  document.getElementById("btn-run-refresh").addEventListener("click", loadTaskRuns);

  adminBound = true;
}

function renderSystemStrip() {
  ensureAdminShell();
  const s = systemInfo || {};
  const jurSel = document.getElementById("adm-ww-jur");
  if (jurSel && jurSel.options.length <= 1) {
    jurSel.innerHTML = jurOptionsHtml(true);
  }
  const ev = s.evals || {};
  const evEl = document.getElementById("adm-evals-summary");
  if (evEl) {
    evEl.textContent = `Golden dataset: ${ev.golden_total ?? 0} case(s) (${ev.golden_verified ?? 0} hand-verified) · ${ev.candidates_total ?? 0} candidate(s).`;
  }
  document.getElementById("admin-sys-strip").innerHTML = `
    <div class="chips" style="align-items:center;justify-content:space-between;">
      <div class="chips">
        <span class="chip">DB: <strong>${esc(s.db_size_mb ?? 0)} MB</strong></span>
        <span class="chip">Branch: <strong>${esc(s.git_branch || "n/a")}</strong></span>
        <span class="chip">Dirty files: <strong>${esc(s.git_dirty_count ?? 0)}</strong></span>
        <span class="chip">Last commit: <strong>${esc(s.git_last_commit || "n/a")}</strong></span>
      </div>
      <span class="muted">${esc(s.repo_root || "")}</span>
    </div>
  `;
}

async function loadTaskRuns() {
  ensureAdminShell();
  const data = await getJson("/api/tasks");
  const runs = data.runs || [];
  if (!selectedRunId && runs.length) selectedRunId = runs[0].run_id;

  const listBody = document.getElementById("runner-list-body");
  listBody.innerHTML = runs.map(r => {
    const active = r.run_id === selectedRunId ? "background:rgba(56,189,248,0.12);" : "";
    return `
      <tr style="cursor:pointer;${active}" onclick="selectTaskRun('${esc(r.run_id)}')">
        <td><strong>${esc(r.label)}</strong><div class="muted">#${esc(r.run_id)} &bull; ${r.line_count} lines</div></td>
        <td><span class="badge st-${esc(r.status).toUpperCase()}">${esc(r.status)}</span></td>
        <td style="white-space:nowrap;">${fmtSec(r.elapsed_sec)}</td>
      </tr>
    `;
  }).join("") || `<tr><td colspan="3" class="muted">No tasks run yet in this session.</td></tr>`;

  const stopBtn = document.getElementById("btn-run-stop");
  if (selectedRunId) {
    const detail = await getJson(`/api/tasks/${encodeURIComponent(selectedRunId)}`);
    if (detail && detail.run) {
      const r = detail.run;
      document.getElementById("runner-status-sub").textContent =
        `${r.label} — ${r.status.toUpperCase()} (elapsed ${fmtSec(r.elapsed_sec)}${r.exit_code !== null ? `, exit=${r.exit_code}` : ""})`;
      const box = document.getElementById("runner-log-box");
      const atBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 60;
      box.textContent = (r.logs || []).join("\n") || "(waiting for output...)";
      if (atBottom) box.scrollTop = box.scrollHeight;
      stopBtn.classList.toggle("hidden", r.status !== "running");
      return;
    }
  }
  stopBtn.classList.add("hidden");
}

function selectTaskRun(runId) {
  selectedRunId = runId;
  loadTaskRuns();
}

// =========================================================================
// TAB 4: PARITY MATRIX
// =========================================================================
function renderParity(d) {
  const jurs = d.parity?.jurisdictions || [];
  if (!jurs.length) {
    document.getElementById("view-parity").innerHTML = `<div class="swarm-card">No parity_report.json found.</div>`;
    return;
  }
  const compOrder = [
    "spatial_boundaries", "elected_roster", "meeting_feed",
    "votes_and_impact", "before_the_vote", "lifecycles_and_distribution"
  ];
  const rows = jurs.map(j => {
    const cells = compOrder.map(c => {
      const info = j.components?.[c];
      if (!info) return `<td class="muted">-</td>`;
      const cls = info.status === "pass" ? "PASS" : info.status === "exempt" ? "EXEMPT" : info.status === "fail" ? "FAIL" : "WARN";
      return `<td title="${esc(info.detail)}"><span class="badge st-${cls}">${esc(info.status)}</span></td>`;
    }).join("");
    const issueText = (j.issues || []).map(i => `${i.component}: ${i.detail}`).join(" | ");
    return `
      <tr>
        <td><strong>${esc(j.slug)}</strong></td>
        <td><span class="badge st-${j.gate_passed ? "PASS" : "FAIL"}">${j.gate_passed ? "PROMOTED" : "QUARANTINED"}</span></td>
        ${cells}
        <td class="muted" style="min-width:220px;">${esc(issueText || "Clean")}</td>
      </tr>
    `;
  }).join("");

  document.getElementById("view-parity").innerHTML = `
    <div class="swarm-card">
      <div class="swarm-head">
        <div>
          <h2 class="swarm-title">Jurisdiction Dual-Layer Parity Matrix (${jurs.length} active)</h2>
          <div class="muted">Source: public/data/parity_report.json (${esc(d.parity.generated_at || "")})</div>
        </div>
        <button class="btn-primary btn-sm" onclick="launchTask('swarm_parity', {dry_run:true, profile:'laptop', limit:5}, true)">Run Parity Check</button>
      </div>
      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              <th>Jurisdiction</th><th>Gate</th><th>Spatial</th><th>Roster</th>
              <th>Feed</th><th>Votes</th><th>Previews</th><th>Distribution</th><th>Open Notes / Gaps</th>
            </tr>
          </thead>
          <tbody>${rows}</tbody>
        </table>
      </div>
    </div>
  `;
}

// =========================================================================
// TAB 5: AUTO-POLLING & SITE INTAKE
// =========================================================================
function renderAutomation(d) {
  const host = document.getElementById("view-automation");
  const ctrl = d.poller?.control || {};
  const pst = d.poller?.state || {};

  if (!automationFormBound) {
    host.innerHTML = `
      <div class="swarm-card">
        <div class="swarm-head">
          <div>
            <h2 class="swarm-title">Site Intake Poller &amp; Auto-Swarm Trigger</h2>
            <div class="muted">Controls <code>build/ops_control.json</code> read by <code>scripts/ops_poller.py</code>. When ON, new location requests automatically enqueue an onboarding swarm and run the orchestrator.</div>
          </div>
          <span id="auto-status-badge" class="badge st-DISABLED">OFF</span>
        </div>

        <div id="auto-summary" class="hb-box" style="margin-bottom:14px;"></div>

        <div class="form-grid">
          <label class="field">
            Site Intake API URL (Cloudflare D1 /api/intake)
            <input type="text" id="cfg-intake-url" placeholder="https://your-site.pages.dev/api/intake?status=open" />
          </label>
          <label class="field">
            Poll Interval (seconds)
            <input type="number" id="cfg-interval" min="10" max="3600" />
          </label>
          <label class="field">
            GitHub Repo (optional coverage-request issues)
            <input type="text" id="cfg-gh-repo" placeholder="BryanTeisl/civics" />
          </label>
          <label class="field">
            Max Jobs Per Cycle &amp; Hardware Profile
            <div style="display:flex;gap:8px;">
              <input type="number" id="cfg-max-jobs" min="1" max="20" style="width:90px;" />
              <select id="cfg-profile">
                <option value="desktop">desktop (7b/3b)</option>
                <option value="laptop">laptop (3b/1.5b)</option>
              </select>
            </div>
          </label>
        </div>

        <div style="margin-top:12px;display:flex;flex-wrap:wrap;gap:18px;">
          <label class="check-row"><input type="checkbox" id="cfg-enabled" /> Poller Enabled (ON)</label>
          <label class="check-row"><input type="checkbox" id="cfg-trigger-swarms" /> Auto-trigger Swarms on new requests</label>
          <label class="check-row"><input type="checkbox" id="cfg-poll-queued" /> Also drain existing queued agent_jobs</label>
          <label class="check-row"><input type="checkbox" id="cfg-poll-gh" /> Poll GitHub coverage-request issues</label>
          <label class="check-row"><input type="checkbox" id="cfg-auto-export" /> Run export after swarm batch</label>
        </div>

        <div style="margin-top:14px;display:flex;gap:10px;flex-wrap:wrap;align-items:center;">
          <button id="save-poller-cfg" class="btn-primary">Save Poller Settings</button>
          <span id="save-cfg-msg" class="muted"></span>
        </div>
      </div>

      <div class="swarm-card">
        <h2 class="swarm-title">Test New Location Request Trigger (Local Simulation)</h2>
        <div class="muted">Simulates a resident requesting a new city from the site to verify that the poller creates the onboarding workflow and triggers the swarm when ON.</div>
        <div style="display:flex;gap:10px;flex-wrap:wrap;margin-top:10px;">
          <input type="text" id="sim-place" placeholder="e.g. Loveland" style="max-width:260px;" />
          <input type="text" id="sim-url" placeholder="Optional portal URL (e.g. https://lovgov.org)" style="max-width:340px;" />
          <button id="send-sim-req" class="btn-primary">Simulate Location Request</button>
          <span id="sim-msg" class="muted"></span>
        </div>
      </div>

      <div class="swarm-card">
        <h2 class="swarm-title">Recent Poller Events</h2>
        <div class="table-wrap">
          <table>
            <thead><tr><th>Time (Local)</th><th>Level</th><th>Message</th></tr></thead>
            <tbody id="poller-events-body"></tbody>
          </table>
        </div>
      </div>
    `;

    document.getElementById("cfg-intake-url").value = ctrl.intake_url || "";
    document.getElementById("cfg-interval").value = ctrl.poll_interval_sec || 60;
    document.getElementById("cfg-gh-repo").value = ctrl.github_repo || "BryanTeisl/civics";
    document.getElementById("cfg-max-jobs").value = ctrl.max_jobs_per_cycle || 3;
    document.getElementById("cfg-profile").value = ctrl.profile || "desktop";
    document.getElementById("cfg-enabled").checked = Boolean(ctrl.enabled);
    document.getElementById("cfg-trigger-swarms").checked = Boolean(ctrl.auto_trigger_swarms);
    document.getElementById("cfg-poll-queued").checked = Boolean(ctrl.poll_queued_agent_jobs);
    document.getElementById("cfg-poll-gh").checked = Boolean(ctrl.poll_github_issues);
    document.getElementById("cfg-auto-export").checked = Boolean(ctrl.auto_export_after_swarm);

    document.getElementById("save-poller-cfg").addEventListener("click", async () => {
      const payload = {
        enabled: document.getElementById("cfg-enabled").checked,
        intake_url: document.getElementById("cfg-intake-url").value.trim(),
        poll_interval_sec: Number(document.getElementById("cfg-interval").value || 60),
        github_repo: document.getElementById("cfg-gh-repo").value.trim(),
        max_jobs_per_cycle: Number(document.getElementById("cfg-max-jobs").value || 3),
        profile: document.getElementById("cfg-profile").value,
        auto_trigger_swarms: document.getElementById("cfg-trigger-swarms").checked,
        poll_queued_agent_jobs: document.getElementById("cfg-poll-queued").checked,
        poll_github_issues: document.getElementById("cfg-poll-gh").checked,
        auto_export_after_swarm: document.getElementById("cfg-auto-export").checked,
      };
      await postJson("/api/poller/control", payload);
      showToast("Poller settings saved.");
      refresh();
    });

    document.getElementById("send-sim-req").addEventListener("click", async () => {
      const place = document.getElementById("sim-place").value.trim();
      const url = document.getElementById("sim-url").value.trim();
      if (!place) return;
      await postJson("/api/poller/simulate", { place_name: place, portal_url: url });
      document.getElementById("sim-place").value = "";
      document.getElementById("sim-url").value = "";
      showToast(`Queued test request for "${place}".`);
      refresh();
    });

    automationFormBound = true;
  }

  const badge = document.getElementById("auto-status-badge");
  const stLabel = pst.daemon_alive ? (pst.status || "ACTIVE") : (ctrl.enabled ? "DAEMON_STOPPED" : "OFF");
  badge.textContent = stLabel;
  badge.className = `badge st-${pst.daemon_alive ? (pst.status || "ACTIVE").toUpperCase() : (ctrl.enabled ? "WARN" : "DISABLED")}`;
  document.getElementById("cfg-enabled").checked = Boolean(ctrl.enabled);

  document.getElementById("auto-summary").innerHTML = `
    <div><strong>Daemon:</strong> ${pst.daemon_alive ? "Online (PID " + esc(pst.pid) + ")" : "Not running — start <code>scripts\\start_ops_console.bat</code> or <code>python scripts\\ops_poller.py</code>"}</div>
    <div class="muted">Last Poll: <span title="${esc(pst.last_poll_at || "")}">${esc(fmtLocalTime(pst.last_poll_at || "never"))}</span> &bull; Last Trigger: <span title="${esc(pst.last_trigger_at || "")}">${esc(fmtLocalTime(pst.last_trigger_at || "never"))}</span> &bull; ${esc(pst.last_summary || "")}</div>
  `;

  const evRows = (pst.recent_events || []).map(ev => `
    <tr>
      <td style="white-space:nowrap;" class="muted" title="${esc(ev.ts)}">${esc(fmtLocalTime(ev.ts))}</td>
      <td><span class="badge st-${ev.level === "ERROR" ? "ERROR" : ev.level === "WARN" ? "WARN" : "OK"}">${esc(ev.level)}</span></td>
      <td style="overflow-wrap:anywhere;">${esc(ev.message)}</td>
    </tr>
  `).join("") || `<tr><td colspan="3" class="muted">No poller events recorded yet.</td></tr>`;
  document.getElementById("poller-events-body").innerHTML = evRows;
}

// =========================================================================
// TAB 6: HEARTBEATS & PROPOSALS
// =========================================================================
function renderHeartbeats(d) {
  const hbRows = (d.heartbeats || []).map(h => `
    <tr>
      <td><strong>${esc(h.worker_name)}</strong></td>
      <td><span class="badge st-${esc(h.status)}">${esc(h.status)}</span></td>
      <td>${esc(h.stage)}</td>
      <td>${h.current_idx}/${h.total_items}</td>
      <td>${fmtSec(h.elapsed_sec)}</td>
      <td>${fmtSec(h.heartbeat_age_sec)} ago</td>
      <td class="muted" style="overflow-wrap:anywhere;">${esc(h.detail)}</td>
    </tr>
  `).join("") || `<tr><td colspan="7" class="muted">No worker_heartbeats entries recorded yet.</td></tr>`;

  const onboardingBriefs = (d.proposals || []).filter(p => p.kind === "onboarding_first_look");
  const briefRows = onboardingBriefs.map((b, idx) => {
    const f = b.findings || {};
    const ready = b.readiness === "ready_to_activate";
    const badgeCls = ready ? "st-pass" : "st-warn";
    const badgeTxt = ready ? "READY" : "OPERATOR ACTION";
    const actionsHtml = (b.operator_actions || []).map(a => `<div style="margin-bottom:4px;">• ${esc(a)}</div>`).join("");
    const cmds = b.suggested_commands || [];
    const cmdHtml = cmds.length
      ? `<div style="margin-top:6px;"><code style="font-size:11px;display:block;padding:6px;background:rgba(15,23,42,.8);border-radius:6px;overflow-wrap:anywhere;">${esc(cmds[0])}</code>
         <button class="btn" style="margin-top:4px;font-size:11px;padding:3px 8px;" onclick="copyFirstLookCmd(${idx})">Copy Command</button></div>`
      : "";
    return `
      <tr>
        <td><strong>${esc(b.name)}</strong><div class="muted" style="font-size:11px;">${esc(b.jurisdiction_id)}</div></td>
        <td><span class="badge ${badgeCls}">${badgeTxt}</span></td>
        <td style="font-size:12px;">
          <div><strong>${esc(f.detected_adapter || "unclaimed")}</strong></div>
          <div class="muted" style="overflow-wrap:anywhere;">${esc(f.portal_url || "No portal URL")}</div>
          <div class="muted">${f.minutes_count || 0} min · ${f.agenda_count || 0} agd · ${f.active_entities || 0} officials</div>
        </td>
        <td style="font-size:12px;">${actionsHtml}${cmdHtml}</td>
        <td class="muted" style="font-size:11px;">${esc(fmtLocalTime(b.modified_at))}</td>
      </tr>
    `;
  }).join("") || `<tr><td colspan="5" class="muted">No onboarding first-look briefs yet. Run an Onboarding DAG to generate one.</td></tr>`;

  window._firstLookCmds = onboardingBriefs.map(b => (b.suggested_commands || [])[0] || "");
  window.copyFirstLookCmd = function(idx) {
    const cmd = (window._firstLookCmds || [])[idx] || "";
    if (!cmd) return;
    navigator.clipboard.writeText(cmd).then(() => toast("Copied suggested CLI command")).catch(() => toast("Copy failed"));
  };

  const propRows = (d.proposals || []).map(p => `
    <tr><td>${esc(p.path)}</td><td>${p.size_bytes} B</td><td class="muted">${esc(fmtLocalTime(p.modified_at))}</td></tr>
  `).join("") || `<tr><td colspan="3" class="muted">No pending JSON proposals in proposals/.</td></tr>`;

  document.getElementById("view-heartbeats").innerHTML = `
    <div class="swarm-card">
      <h2 class="swarm-title">Onboarding First-Look Briefs (Operator Action Queue)</h2>
      <div class="table-wrap">
        <table>
          <thead><tr><th>Jurisdiction</th><th>Readiness</th><th>First-Look Findings</th><th>Operator Actions &amp; Command</th><th>Updated</th></tr></thead>
          <tbody>${briefRows}</tbody>
        </table>
      </div>
    </div>
    <div class="swarm-card">
      <h2 class="swarm-title">Raw Worker Heartbeats (progress_monitor.py)</h2>
      <div class="table-wrap">
        <table>
          <thead><tr><th>Worker</th><th>Status</th><th>Stage</th><th>Progress</th><th>Elapsed</th><th>Heartbeat Age</th><th>Detail</th></tr></thead>
          <tbody>${hbRows}</tbody>
        </table>
      </div>
    </div>
    <div class="swarm-card">
      <h2 class="swarm-title">Pending Agent Proposals (proposals/)</h2>
      <div class="table-wrap">
        <table>
          <thead><tr><th>File</th><th>Size</th><th>Modified</th></tr></thead>
          <tbody>${propRows}</tbody>
        </table>
      </div>
    </div>
  `;
}

function buildMarkdownReport(d) {
  const ps = d.parity?.summary || {};
  const minQ = d.db?.documents_minutes || {};
  const qa = d.db?.events_qa || {};
  const lines = [
    `# CivicPulse Current State Assessment (${d.generated_at})`,
    "",
    `- **Active Jurisdictions Promoted:** ${ps.internal_gate_passed ?? 0}/${ps.total_active ?? 0} (${ps.critical_failures ?? 0} critical, ${ps.open_gap_tickets ?? 0} non-critical gaps)`,
    `- **Events & Votes:** ${d.db?.total_events ?? 0} events (${qa.verified ?? 0} verified, ${qa.needs_review ?? 0} needs_review), ${d.db?.total_votes ?? 0} roll-call votes`,
    `- **Minutes Queue:** ${minQ.pending ?? 0} pending / ${minQ.processed ?? 0} processed / ${minQ.dead_letter ?? 0} dead_letter / ${minQ.skipped ?? 0} skipped`,
    `- **Auto-Poller:** ${d.poller?.control?.enabled ? "ON" : "OFF"} (${d.poller?.state?.status || "unknown"})`,
    "",
    "## Agent Swarms",
  ];
  for (const sw of (d.swarms || [])) {
    lines.push(`### ${sw.name} [${sw.status}]`);
    for (const a of (sw.agents || [])) {
      lines.push(`- **${a.name}**: \`${a.status}\` (jobs: ${a.total_jobs}${a.extra_metric ? ` — ${a.extra_metric}` : ""})`);
    }
  }
  return lines.join("\n");
}

async function refresh() {
  try {
    const d = await getJson("/api/snapshot");
    lastSnapshot = d;
    renderHeaderPoller(d);
    renderKpis(d);
    renderSwarms(d);
    renderParity(d);
    renderAutomation(d);
    renderHeartbeats(d);
    if (uiState.activeTab === "admin") loadTaskRuns();
    document.getElementById("last-updated").textContent = "Updated " + new Date().toLocaleTimeString();
  } catch (e) {
    document.getElementById("last-updated").textContent = "Refresh error: " + e.message;
  }
}

async function loadSystemInfo() {
  try {
    systemInfo = await getJson("/api/admin/system");
    renderSystemStrip();
  } catch (_) {}
}

document.querySelectorAll(".tab").forEach(btn => {
  btn.addEventListener("click", () => {
    uiState.activeTab = btn.dataset.tab;
    saveUiState();
    applyActiveTab();
  });
});

document.getElementById("active-tasks-pill").addEventListener("click", () => {
  uiState.activeTab = "admin";
  saveUiState();
  applyActiveTab();
});

document.getElementById("toggle-poller").addEventListener("click", async () => {
  const current = Boolean(lastSnapshot?.poller?.control?.enabled);
  await postJson("/api/poller/control", { enabled: !current });
  refresh();
});

const pollBtn = document.getElementById("toggle-poll");
function syncPollBtn() {
  pollBtn.textContent = uiState.autoPoll ? "Auto-Refresh: ON (3s)" : "Auto-Refresh: PAUSED";
}
pollBtn.addEventListener("click", () => {
  uiState.autoPoll = !uiState.autoPoll;
  saveUiState();
  syncPollBtn();
});

document.getElementById("refresh-now").addEventListener("click", () => {
  refresh();
  loadSystemInfo();
  if (uiState.activeTab === "ingestion") loadIngestion();
  if (uiState.activeTab === "swarms") loadAgentJobs();
  if (uiState.activeTab === "admin") loadTaskRuns();
});

document.getElementById("copy-md").addEventListener("click", async () => {
  if (!lastSnapshot) return;
  await navigator.clipboard.writeText(buildMarkdownReport(lastSnapshot));
  const btn = document.getElementById("copy-md");
  btn.textContent = "Copied!";
  setTimeout(() => { btn.textContent = "Copy Markdown"; }, 1500);
});

loadSystemInfo().then(() => {
  ensureSwarmsShell();
  ensureIngestionShell();
  ensureAdminShell();
  renderSystemStrip();
  applyActiveTab();
  syncPollBtn();
  refresh();
  setInterval(() => { if (uiState.autoPoll) refresh(); }, 3000);
});
</script>
</body>
</html>
"""


def make_handler(
    db_path: Path,
    parity_path: Path,
    proposals_dir: Path,
    runner: Optional[ops_admin.TaskRunner] = None,
):
    task_runner = runner or ops_admin.TaskRunner(repo_root=REPO_ROOT)

    class OpsHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send_json(self, obj: Any, status: int = 200) -> None:
            payload = json.dumps(obj).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(payload)

        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            qs = urllib.parse.parse_qs(parsed.query)

            def q(key: str, default: str = "") -> str:
                return (qs.get(key) or [default])[0]

            if path == "/api/snapshot":
                self._send_json(collect_snapshot(db_path, parity_path, proposals_dir, runner=task_runner))
                return

            if path == "/api/admin/system":
                self._send_json(ops_admin.get_admin_system_info(db_path, REPO_ROOT))
                return

            if path == "/api/ingestion/overview":
                self._send_json(ops_admin.get_ingestion_overview(db_path))
                return

            if path == "/api/ingestion/documents":
                self._send_json(
                    ops_admin.query_documents(
                        db_path,
                        status=q("status", "all"),
                        doc_type=q("doc_type", "all"),
                        jurisdiction_id=q("jurisdiction_id", ""),
                        search=q("search", ""),
                        limit=int(q("limit", "100") or 100),
                        offset=int(q("offset", "0") or 0),
                    )
                )
                return

            if path == "/api/jobs":
                self._send_json(
                    ops_admin.query_agent_jobs(
                        db_path,
                        status=q("status", "all"),
                        job_type=q("job_type", "all"),
                        jurisdiction_id=q("jurisdiction_id", ""),
                        search=q("search", ""),
                        limit=int(q("limit", "120") or 120),
                    )
                )
                return

            if path == "/api/tasks":
                self._send_json({"runs": task_runner.list_runs(include_logs=False)})
                return

            if path.startswith("/api/tasks/"):
                run_id = path.split("/api/tasks/", 1)[1].strip("/")
                run = task_runner.get_run(run_id)
                if run is None:
                    self._send_json({"ok": False, "error": "Unknown run_id"}, status=404)
                else:
                    self._send_json({"ok": True, "run": run})
                return

            body = HTML_PAGE.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0") or 0)
            raw = self.rfile.read(length) if length > 0 else b"{}"
            try:
                body = json.loads(raw.decode("utf-8"))
            except Exception:
                self._send_json({"ok": False, "error": "Invalid JSON"}, status=400)
                return
            if not isinstance(body, dict):
                body = {}

            if self.path == "/api/poller/control":
                ctrl = _save_control(body)
                self._send_json({"ok": True, "control": ctrl})
                return

            if self.path == "/api/poller/simulate":
                place = str(body.get("place_name") or "").strip()
                url = str(body.get("portal_url") or "").strip()
                if not place:
                    self._send_json({"ok": False, "error": "place_name required"}, status=400)
                    return
                item = _queue_simulated_request(place, url)
                self._send_json({"ok": True, "queued": item})
                return

            if self.path == "/api/ingestion/documents/action":
                res = ops_admin.update_documents(
                    db_path,
                    body.get("doc_ids") or [],
                    str(body.get("action") or ""),
                    new_doc_type=body.get("new_doc_type"),
                )
                self._send_json(res, status=200 if res.get("ok") else 400)
                return

            if self.path == "/api/ingestion/bulk_requeue":
                res = ops_admin.bulk_requeue_documents(
                    db_path,
                    status=str(body.get("status") or "dead_letter"),
                    doc_type=str(body.get("doc_type") or "minutes"),
                    jurisdiction_id=str(body.get("jurisdiction_id") or ""),
                )
                self._send_json(res, status=200 if res.get("ok") else 400)
                return

            if self.path == "/api/jobs/action":
                res = ops_admin.update_agent_jobs(
                    db_path,
                    body.get("job_ids") or [],
                    str(body.get("action") or ""),
                )
                self._send_json(res, status=200 if res.get("ok") else 400)
                return

            if self.path == "/api/jobs/bulk_requeue":
                res = ops_admin.bulk_requeue_agent_jobs(
                    db_path,
                    statuses=body.get("statuses") or ("dead_letter", "failed", "quarantined", "blocked"),
                    job_type=str(body.get("job_type") or ""),
                    jurisdiction_id=str(body.get("jurisdiction_id") or ""),
                )
                self._send_json(res, status=200 if res.get("ok") else 400)
                return

            if self.path == "/api/tasks/run":
                task_id = str(body.get("task_id") or "").strip()
                params = body.get("params") if isinstance(body.get("params"), dict) else {}
                try:
                    run = task_runner.start(task_id, params, db_path=db_path)
                    self._send_json({"ok": True, "run": run})
                except ValueError as exc:
                    self._send_json({"ok": False, "error": str(exc)}, status=400)
                return

            if self.path == "/api/tasks/stop":
                res = task_runner.stop(str(body.get("run_id") or ""))
                self._send_json(res, status=200 if res.get("ok") else 400)
                return

            if self.path == "/api/tasks/clear":
                removed = task_runner.clear_finished()
                self._send_json({"ok": True, "removed": removed})
                return

            self._send_json({"ok": False, "error": "Unknown endpoint"}, status=404)

    return OpsHandler


def main() -> None:
    parser = argparse.ArgumentParser(description="Run CivicPulse local Admin, Ingestion & Swarm Ops Console.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--parity", type=Path, default=DEFAULT_PARITY)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()

    url = f"http://{args.host}:{args.port}"
    server = ThreadingHTTPServer(
        (args.host, args.port),
        make_handler(args.db, args.parity, DEFAULT_PROPOSALS),
    )
    print(f"[OPS-UI] CivicPulse Local Admin & Swarm Ops Console running at {url} (Ctrl+C to stop)")
    if not args.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[OPS-UI] Stopped.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
