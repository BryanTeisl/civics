"""Local-only CivicPulse Current State & Agent Swarm Reporting Dashboard.

Strictly for local operator visibility (lives in scripts/, never deployed to public/).
Features:
- Persistent UI state (open <details> dropdowns, active tab, auto-refresh toggle) via localStorage
- Responsive non-overflowing tables & full job-status badge styling
- Live ON/OFF control panel & test-request simulator for scripts/ops_poller.py
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import urllib.request
import webbrowser
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional


REPO_ROOT = Path(__file__).resolve().parent.parent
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
                "job_types": ["parity_audit", "dual_checklist", "lifecycles_and_distribution"],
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
    for p in sorted(proposals_dir.rglob("*.json")):
        try:
            stat = p.stat()
            items.append({
                "path": str(p.relative_to(REPO_ROOT)),
                "size_bytes": stat.st_size,
                "modified_at": datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat(),
            })
        except Exception:
            pass
    return items[:50]


def collect_snapshot(
    db_path: Path = DEFAULT_DB,
    parity_path: Path = DEFAULT_PARITY,
    proposals_dir: Path = DEFAULT_PROPOSALS,
    stall_threshold_sec: float = 45.0,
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
    # Mark daemon stale if no state update in > max(120s, 2.5 * poll_interval)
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
            "failed_or_dl": sum(1 for x in wjobs if x["status"] in ("dead_letter", "quarantined", "failed")),
        }
        for wid, wjobs in sorted(workflows.items())
    ]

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
    }


HTML_PAGE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>CivicPulse Local Agent &amp; Swarm Ops Console</title>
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
    background: rgba(11, 16, 32, 0.95);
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
    border-radius: 8px; padding: 7px 12px; font-size: 12px; cursor: pointer; font-weight: 600;
  }
  button:hover { border-color: var(--blue); }
  button.btn-on { background: rgba(34, 197, 94, 0.16); border-color: rgba(34, 197, 94, 0.5); color: #4ade80; }
  button.btn-off { background: rgba(100, 116, 139, 0.16); border-color: rgba(100, 116, 139, 0.45); color: #cbd5e1; }
  button.btn-primary { background: rgba(56, 189, 248, 0.16); border-color: rgba(56, 189, 248, 0.5); color: #7dd3fc; }
  .muted { color: var(--muted); font-size: 12px; }
  main { max-width: 1480px; margin: 0 auto; padding: 20px 24px 48px; }
  .kpis {
    display: grid; grid-template-columns: repeat(auto-fit, minmax(210px, 1fr));
    gap: 14px; margin-bottom: 20px;
  }
  .kpi {
    background: var(--panel); border: 1px solid var(--border); border-radius: 12px; padding: 14px 16px; min-width: 0;
  }
  .kpi-label { font-size: 11px; text-transform: uppercase; letter-spacing: 0.6px; color: var(--muted); }
  .kpi-val { font-size: 24px; font-weight: 700; margin: 4px 0 2px; overflow: hidden; text-overflow: ellipsis; }
  .kpi-sub { font-size: 12px; color: var(--muted); }
  .tabs { display: flex; gap: 8px; flex-wrap: wrap; margin-bottom: 18px; border-bottom: 1px solid var(--border); padding-bottom: 10px; }
  .tab { background: transparent; border: 1px solid transparent; color: var(--muted); font-size: 13px; }
  .tab.active { background: var(--panel-2); border-color: var(--border); color: var(--text); }
  .swarm-card {
    background: var(--panel); border: 1px solid var(--border); border-radius: 14px;
    padding: 18px; margin-bottom: 18px; min-width: 0; overflow: hidden;
  }
  .swarm-head {
    display: flex; justify-content: space-between; align-items: flex-start; gap: 12px;
    margin-bottom: 14px; flex-wrap: wrap;
  }
  .swarm-title { margin: 0; font-size: 16px; }
  .agent-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(min(100%, 420px), 1fr));
    gap: 16px;
  }
  .agent-card {
    background: var(--panel-2); border: 1px solid var(--border); border-radius: 11px; padding: 15px;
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
  .st-OK, .st-HEALTHY, .st-PASS, .st-APPROVED, .st-COMPLETED, .st-DONE, .st-ACTIVE, .st-ENABLED {
    background: rgba(34, 197, 94, 0.13); color: #4ade80; border: 1px solid rgba(34, 197, 94, 0.35);
  }
  .st-QUEUED, .st-WARN, .st-REQUEUED, .st-EVAL_PENDING, .st-QUARANTINED, .st-PAUSED {
    background: rgba(245, 158, 11, 0.14); color: #fbbf24; border: 1px solid rgba(245, 158, 11, 0.42);
  }
  .st-DEGRADED, .st-STALLED, .st-FAIL, .st-FAILED, .st-DEAD_LETTER, .st-ERROR {
    background: rgba(239, 68, 68, 0.16); color: #f87171; border: 1px solid rgba(239, 68, 68, 0.45);
  }
  .st-IDLE, .st-EXEMPT, .st-DISABLED, .st-NOT_RUNNING, .st-STOPPED {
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
  details { font-size: 12px; min-width: 0; }
  summary { cursor: pointer; color: var(--blue); font-weight: 600; user-select: none; }
  .table-wrap {
    width: 100%; overflow-x: auto; margin-top: 8px;
    border: 1px solid var(--border); border-radius: 8px; background: rgba(11, 16, 32, 0.45);
  }
  table { width: 100%; table-layout: fixed; border-collapse: collapse; font-size: 12px; }
  th, td {
    text-align: left; padding: 8px 10px; border-bottom: 1px solid var(--border);
    vertical-align: top;
  }
  tbody tr:last-child td { border-bottom: none; }
  th { color: var(--muted); font-weight: 600; font-size: 11px; text-transform: uppercase; white-space: nowrap; }
  .col-id { white-space: nowrap; width: 58px; color: var(--muted); }
  .col-target { white-space: nowrap; max-width: 150px; overflow: hidden; text-overflow: ellipsis; }
  .col-status { white-space: nowrap; }
  .col-tries { white-space: nowrap; text-align: center; width: 52px; }
  .err {
    color: #fca5a5; font-family: ui-monospace, Consolas, monospace; font-size: 11px;
    overflow-wrap: anywhere; word-break: break-word; min-width: 160px;
  }
  .form-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(260px, 1fr)); gap: 12px; margin-top: 12px; }
  label.field { display: flex; flex-direction: column; gap: 5px; font-size: 12px; color: var(--muted); }
  input[type="text"], input[type="number"], select {
    background: #0b1020; color: var(--text); border: 1px solid var(--border);
    border-radius: 8px; padding: 8px 10px; font-size: 13px; width: 100%;
  }
  .check-row { display: flex; align-items: center; gap: 8px; font-size: 13px; color: var(--text); margin-top: 6px; }
  .hidden { display: none; }
</style>
</head>
<body>
<header>
  <div class="brand">
    <h1>CivicPulse Agent &amp; Swarm Ops Console</h1>
    <span class="local-pill">Local Only</span>
    <span id="poller-pill" class="badge st-DISABLED">Poller: OFF</span>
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
    <button class="tab" data-tab="parity">Current State &amp; Parity Matrix</button>
    <button class="tab" data-tab="automation">Auto-Polling &amp; Site Intake</button>
    <button class="tab" data-tab="heartbeats">Heartbeats &amp; Proposals</button>
  </div>

  <section id="view-swarms"></section>
  <section id="view-parity" class="hidden"></section>
  <section id="view-automation" class="hidden"></section>
  <section id="view-heartbeats" class="hidden"></section>
</main>

<script>
const STORAGE_KEY = "civicpulse_ops_ui_v2";
let uiState = loadUiState();
let lastSnapshot = null;
let automationFormBound = false;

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

// Persist <details> open/close state across every auto-refresh (capture=true because toggle doesn't bubble)
document.addEventListener("toggle", (e) => {
  const el = e.target;
  if (el && el.tagName === "DETAILS" && el.dataset.persistKey) {
    uiState.openDetails[el.dataset.persistKey] = Boolean(el.open);
    saveUiState();
  }
}, true);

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

function applyActiveTab() {
  document.querySelectorAll(".tab").forEach(b => {
    b.classList.toggle("active", b.dataset.tab === uiState.activeTab);
  });
  ["swarms", "parity", "automation", "heartbeats"].forEach(id => {
    document.getElementById("view-" + id).classList.toggle("hidden", id !== uiState.activeTab);
  });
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
}

function renderKpis(d) {
  const ps = d.parity?.summary || {};
  const minQ = d.db?.documents_minutes || {};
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
      <div class="kpi-sub">${ps.critical_failures ?? 0} critical &bull; ${ps.open_gap_tickets ?? 0} non-critical gaps</div>
    </div>
    <div class="kpi">
      <div class="kpi-label">Events &amp; QA Trust</div>
      <div class="kpi-val">${d.db?.total_events ?? 0}</div>
      <div class="kpi-sub">${qa.verified ?? 0} verified &bull; ${qa.needs_review ?? 0} needs_review &bull; ${d.db?.total_votes ?? 0} votes</div>
    </div>
    <div class="kpi">
      <div class="kpi-label">Minutes Queue</div>
      <div class="kpi-val">${minQ.pending ?? 0} pending</div>
      <div class="kpi-sub">${minQ.processed ?? 0} processed &bull; ${minQ.skipped ?? 0} skipped</div>
    </div>
    <div class="kpi">
      <div class="kpi-label">Live Workers</div>
      <div class="kpi-val">${runningCount} active${stalledCount ? ` (${stalledCount} stalled)` : ""}</div>
      <div class="kpi-sub">${(d.proposals || []).length} proposal(s) in proposals/</div>
    </div>
    <div class="kpi">
      <div class="kpi-label">Local Ollama Engine</div>
      <div class="kpi-val" style="font-size:17px;margin-top:8px;">${esc(ollamaText)}</div>
      <div class="kpi-sub">${d.ollama?.reachable ? "127.0.0.1:11434 reachable" : "Ollama server not running"}</div>
    </div>
  `;
}

function renderSwarms(d) {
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
                  <thead><tr><th style="width:62px;">ID</th><th style="width:140px;">Target</th><th style="width:118px;">Status</th><th style="width:58px;text-align:center;">Tries</th><th>Error</th></tr></thead>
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
        <td>${w.running}</td>
        <td>${w.failed_or_dl}</td>
      </tr>
    `).join("");
    html += `
      <div class="swarm-card">
        <h2 class="swarm-title">Active Workflow DAG Runs (workflow_id)</h2>
        <div class="table-wrap">
          <table>
            <thead><tr><th>Workflow</th><th>Approved</th><th>Running</th><th>Failed / Dead-Letter</th></tr></thead>
            <tbody>${wrows}</tbody>
          </table>
        </div>
      </div>
    `;
  }
  document.getElementById("view-swarms").innerHTML = html;
}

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

function renderAutomation(d) {
  const host = document.getElementById("view-automation");
  const ctrl = d.poller?.control || {};
  const pst = d.poller?.state || {};

  // Build form shell once so auto-refresh never clobbers text you are typing
  if (!automationFormBound) {
    host.innerHTML = `
      <div class="swarm-card">
        <div class="swarm-head">
          <div>
            <h2 class="swarm-title">Site Intake Poller &amp; Auto-Swarm Trigger</h2>
            <div class="muted">Controls <code>build/ops_control.json</code> read by <code>scripts/ops_poller.py</code>. When ON, new location requests automatically enqueue an onboarding swarm (adapter &rarr; roster + spatial) and run the orchestrator.</div>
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
            <thead><tr><th>Time (UTC)</th><th>Level</th><th>Message</th></tr></thead>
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
      document.getElementById("save-cfg-msg").textContent = "Saved!";
      setTimeout(() => { document.getElementById("save-cfg-msg").textContent = ""; }, 2000);
      refresh();
    });

    document.getElementById("send-sim-req").addEventListener("click", async () => {
      const place = document.getElementById("sim-place").value.trim();
      const url = document.getElementById("sim-url").value.trim();
      if (!place) return;
      await postJson("/api/poller/simulate", { place_name: place, portal_url: url });
      document.getElementById("sim-place").value = "";
      document.getElementById("sim-url").value = "";
      document.getElementById("sim-msg").textContent = `Queued test request for "${place}"!`;
      setTimeout(() => { document.getElementById("sim-msg").textContent = ""; }, 3000);
      refresh();
    });

    automationFormBound = true;
  }

  // Update dynamic status & event table without touching user-editable inputs
  const badge = document.getElementById("auto-status-badge");
  const stLabel = pst.daemon_alive ? (pst.status || "ACTIVE") : (ctrl.enabled ? "DAEMON_STOPPED" : "OFF");
  badge.textContent = stLabel;
  badge.className = `badge st-${pst.daemon_alive ? (pst.status || "ACTIVE").toUpperCase() : (ctrl.enabled ? "WARN" : "DISABLED")}`;
  document.getElementById("cfg-enabled").checked = Boolean(ctrl.enabled);

  document.getElementById("auto-summary").innerHTML = `
    <div><strong>Daemon:</strong> ${pst.daemon_alive ? "Online (PID " + esc(pst.pid) + ")" : "Not running — start <code>scripts\\start_ops_console.bat</code> or <code>python scripts\\ops_poller.py</code>"}</div>
    <div class="muted">Last Poll: ${esc(pst.last_poll_at || "never")} &bull; Last Trigger: ${esc(pst.last_trigger_at || "never")} &bull; ${esc(pst.last_summary || "")}</div>
  `;

  const evRows = (pst.recent_events || []).map(ev => `
    <tr>
      <td style="white-space:nowrap;" class="muted">${esc(ev.ts)}</td>
      <td><span class="badge st-${ev.level === "ERROR" ? "ERROR" : ev.level === "WARN" ? "WARN" : "OK"}">${esc(ev.level)}</span></td>
      <td style="overflow-wrap:anywhere;">${esc(ev.message)}</td>
    </tr>
  `).join("") || `<tr><td colspan="3" class="muted">No poller events recorded yet.</td></tr>`;
  document.getElementById("poller-events-body").innerHTML = evRows;
}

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

  const propRows = (d.proposals || []).map(p => `
    <tr><td>${esc(p.path)}</td><td>${p.size_bytes} B</td><td class="muted">${esc(p.modified_at)}</td></tr>
  `).join("") || `<tr><td colspan="3" class="muted">No pending JSON proposals in proposals/.</td></tr>`;

  document.getElementById("view-heartbeats").innerHTML = `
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
    `- **Minutes Queue:** ${minQ.pending ?? 0} pending / ${minQ.processed ?? 0} processed / ${minQ.skipped ?? 0} skipped`,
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

async function postJson(url, body) {
  const r = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  return r.json();
}

async function refresh() {
  try {
    const r = await fetch("/api/snapshot", { cache: "no-store" });
    const d = await r.json();
    lastSnapshot = d;
    renderHeaderPoller(d);
    renderKpis(d);
    renderSwarms(d);
    renderParity(d);
    renderAutomation(d);
    renderHeartbeats(d);
    document.getElementById("last-updated").textContent = "Updated " + new Date().toLocaleTimeString();
  } catch (e) {
    document.getElementById("last-updated").textContent = "Refresh error: " + e.message;
  }
}

document.querySelectorAll(".tab").forEach(btn => {
  btn.addEventListener("click", () => {
    uiState.activeTab = btn.dataset.tab;
    saveUiState();
    applyActiveTab();
  });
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

document.getElementById("refresh-now").addEventListener("click", refresh);
document.getElementById("copy-md").addEventListener("click", async () => {
  if (!lastSnapshot) return;
  await navigator.clipboard.writeText(buildMarkdownReport(lastSnapshot));
  const btn = document.getElementById("copy-md");
  btn.textContent = "Copied!";
  setTimeout(() => { btn.textContent = "Copy Markdown"; }, 1500);
});

applyActiveTab();
syncPollBtn();
refresh();
setInterval(() => { if (uiState.autoPoll) refresh(); }, 3000);
</script>
</body>
</html>
"""


def make_handler(db_path: Path, parity_path: Path, proposals_dir: Path):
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
            if self.path.startswith("/api/snapshot"):
                self._send_json(collect_snapshot(db_path, parity_path, proposals_dir))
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

            if self.path == "/api/poller/control":
                ctrl = _save_control(body if isinstance(body, dict) else {})
                self._send_json({"ok": True, "control": ctrl})
                return

            if self.path == "/api/poller/simulate":
                place = str((body or {}).get("place_name") or "").strip()
                url = str((body or {}).get("portal_url") or "").strip()
                if not place:
                    self._send_json({"ok": False, "error": "place_name required"}, status=400)
                    return
                item = _queue_simulated_request(place, url)
                self._send_json({"ok": True, "queued": item})
                return

            self._send_json({"ok": False, "error": "Unknown endpoint"}, status=404)

    return OpsHandler


def main() -> None:
    parser = argparse.ArgumentParser(description="Run CivicPulse local Agent & Swarm Ops Console.")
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
    print(f"[OPS-UI] CivicPulse Local Agent & Swarm Console running at {url} (Ctrl+C to stop)")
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
