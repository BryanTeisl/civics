"""Local background batch poller for CivicPulse site intake & automatic swarm triggers.

Reads ON/OFF toggle & settings from build/ops_control.json (managed via the local Ops Console
or edited directly) and writes live telemetry to build/ops_poller_state.json.
Never touches public/ unless auto_export_after_swarm is explicitly enabled.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional


REPO_ROOT = Path(__file__).resolve().parent.parent
BUILD_DIR = REPO_ROOT / "build"
CONTROL_PATH = BUILD_DIR / "ops_control.json"
STATE_PATH = BUILD_DIR / "ops_poller_state.json"
PENDING_SIM_PATH = BUILD_DIR / "ops_simulated_intake.json"
DEFAULT_DB = REPO_ROOT / "core_civic.db"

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


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def load_control() -> Dict[str, Any]:
    BUILD_DIR.mkdir(parents=True, exist_ok=True)
    if not CONTROL_PATH.exists():
        CONTROL_PATH.write_text(json.dumps(DEFAULT_CONTROL, indent=2) + "\n", encoding="utf-8")
        return dict(DEFAULT_CONTROL)
    try:
        data = json.loads(CONTROL_PATH.read_text(encoding="utf-8"))
        merged = dict(DEFAULT_CONTROL)
        merged.update(data if isinstance(data, dict) else {})
        return merged
    except Exception:
        return dict(DEFAULT_CONTROL)


def load_state() -> Dict[str, Any]:
    if not STATE_PATH.exists():
        return {
            "pid": os.getpid(),
            "status": "STARTING",
            "last_poll_at": None,
            "last_trigger_at": None,
            "last_summary": "Initialized",
            "seen_request_keys": [],
            "recent_events": [],
        }
    try:
        return json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {"seen_request_keys": [], "recent_events": []}


def save_state(state: Dict[str, Any]) -> None:
    BUILD_DIR.mkdir(parents=True, exist_ok=True)
    state["pid"] = os.getpid()
    state["updated_at"] = _now_iso()
    state["recent_events"] = (state.get("recent_events") or [])[:40]
    state["seen_request_keys"] = (state.get("seen_request_keys") or [])[-500:]
    tmp = STATE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    tmp.replace(STATE_PATH)


def _log_event(state: Dict[str, Any], level: str, message: str) -> None:
    entry = {"ts": _now_iso(), "level": level, "message": message}
    state.setdefault("recent_events", []).insert(0, entry)
    print(f"[POLLER][{level}] {message}", flush=True)


def _slugify(name: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "_", (name or "").lower()).strip("_")
    return s or "unknown_place"


def _fetch_json(url: str, headers: Optional[Dict[str, str]] = None, timeout: int = 12) -> Any:
    hdrs = {"User-Agent": "CivicPulseOpsPoller/1.0", "Accept": "application/json"}
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, headers=hdrs, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _poll_intake_sources(ctrl: Dict[str, Any], state: Dict[str, Any]) -> List[Dict[str, Any]]:
    discovered: List[Dict[str, Any]] = []

    # 1. Local simulated requests (triggered via Ops Console "Test Location Request" button)
    if PENDING_SIM_PATH.exists():
        try:
            sim_items = json.loads(PENDING_SIM_PATH.read_text(encoding="utf-8"))
            if isinstance(sim_items, list) and sim_items:
                discovered.extend(sim_items)
            PENDING_SIM_PATH.unlink(missing_ok=True)
        except Exception as exc:
            _log_event(state, "WARN", f"Failed reading simulated intake queue: {exc}")

    # 2. Cloudflare D1 /api/intake JSON endpoint (if configured)
    intake_url = str(ctrl.get("intake_url") or "").strip()
    if intake_url:
        hdrs = {}
        token = str(ctrl.get("intake_token") or os.environ.get("CIVICPULSE_INTAKE_TOKEN") or "").strip()
        if token:
            hdrs["Authorization"] = f"Bearer {token}"
        try:
            payload = _fetch_json(intake_url, headers=hdrs)
            items = payload if isinstance(payload, list) else (
                payload.get("requests") or payload.get("items") or payload.get("results") or []
            )
            for it in items:
                if not isinstance(it, dict):
                    continue
                rtype = str(it.get("request_type") or it.get("type") or "new_jurisdiction").lower()
                if rtype not in ("new_jurisdiction", "jurisdiction_request", "coverage_request", "location_request"):
                    continue
                place = str(it.get("jurisdiction_name") or it.get("location") or it.get("name") or "").strip()
                jid = str(it.get("jurisdiction_id") or "").strip()
                req_id = str(it.get("id") or it.get("request_id") or _slugify(place))
                if place or jid:
                    discovered.append({
                        "request_key": f"d1:{req_id}",
                        "source": "site_intake_api",
                        "jurisdiction_id": jid or f"ocd-division/country:us/state:co/place:{_slugify(place)}",
                        "jurisdiction_name": place or jid.split(":")[-1].replace("_", " ").title(),
                        "portal_url": str(it.get("portal_url") or it.get("url") or "").strip(),
                    })
        except urllib.error.HTTPError as exc:
            _log_event(state, "WARN", f"Intake API HTTP {exc.code}: {intake_url}")
        except Exception as exc:
            _log_event(state, "WARN", f"Intake API unreachable: {str(exc)[:140]}")

    # 3. Optional GitHub Issues coverage-request poll
    if ctrl.get("poll_github_issues") and ctrl.get("github_repo"):
        repo = str(ctrl["github_repo"]).strip()
        label = str(ctrl.get("github_label") or "coverage-request").strip()
        gh_url = f"https://api.github.com/repos/{repo}/issues?state=open&labels={label}&per_page=20"
        try:
            issues = _fetch_json(gh_url)
            if isinstance(issues, list):
                for iss in issues:
                    num = iss.get("number")
                    title = str(iss.get("title") or "").strip()
                    place = re.sub(r"^(request|coverage|add)\s*[:\-]\s*", "", title, flags=re.I).strip()
                    if num and place:
                        discovered.append({
                            "request_key": f"gh:{repo}#{num}",
                            "source": "github_issue",
                            "jurisdiction_id": f"ocd-division/country:us/state:co/place:{_slugify(place)}",
                            "jurisdiction_name": place,
                            "portal_url": "",
                        })
        except Exception as exc:
            _log_event(state, "WARN", f"GitHub issues poll error: {str(exc)[:140]}")


    if ctrl.get("intake_url"):
        try:
            from civicpulse.agents.swarm_handlers import sync_intake_to_swarm
            res = sync_intake_to_swarm(
                DEFAULT_DB,
                intake_url=str(ctrl["intake_url"]).strip(),
                admin_token=str(ctrl.get("intake_token") or os.environ.get("ADMIN_API_TOKEN") or "").strip(),
            )
            if res.get("workflows_enqueued", 0) > 0:
                _log_event(state, "INFO", f"Synced {res['workflows_enqueued']} new onboarding workflow(s) from /api/intake")
        except Exception as exc:
            _log_event(state, "WARN", f"sync_intake_to_swarm failed: {str(exc)[:140]}")

    return discovered


def _enqueue_onboarding_swarm(db_path: Path, req: Dict[str, Any]) -> List[int]:
    """Inserts an onboarding DAG (adapter -> roster + spatial) into agent_jobs safely."""
    conn = sqlite3.connect(str(db_path), timeout=10.0)
    conn.execute("PRAGMA journal_mode=WAL;")
    try:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(agent_jobs)").fetchall()}
        if not cols:
            return []

        jid = req["jurisdiction_id"]
        jname = req["jurisdiction_name"]
        slug = jid.split(":")[-1]
        wf_id = f"onboard:{slug}"
        now = _now_iso()
        base_payload = {
            "jurisdiction_id": jid,
            "jurisdiction_name": jname,
            "portal_url": req.get("portal_url", ""),
            "landing_url": req.get("portal_url", ""),
            "source": req.get("source", "site_intake"),
            "request_key": req.get("request_key", ""),
        }

        def _insert_job(job_type: str, target_ref: str, priority: float, depends_on: Optional[int] = None) -> int:
            existing = conn.execute(
                "SELECT job_id FROM agent_jobs WHERE jurisdiction_id=? AND job_type=? AND status IN ('queued','running')",
                (jid, job_type),
            ).fetchone()
            if existing:
                return int(existing[0])

            fields: Dict[str, Any] = {
                "job_type": job_type,
                "jurisdiction_id": jid,
                "target_ref": target_ref,
                "priority_score": priority,
                "status": "queued",
                "attempts": 0,
                "payload_json": json.dumps(base_payload),
                "created_at": now,
                "updated_at": now,
            }
            if "workflow_id" in cols:
                fields["workflow_id"] = wf_id
            if "depends_on_job_id" in cols and depends_on is not None:
                fields["depends_on_job_id"] = depends_on

            valid_fields = {k: v for k, v in fields.items() if k in cols}
            col_names = ", ".join(valid_fields.keys())
            placeholders = ", ".join(["?"] * len(valid_fields))
            cur = conn.execute(
                f"INSERT INTO agent_jobs ({col_names}) VALUES ({placeholders})",
                list(valid_fields.values()),
            )
            return int(cur.lastrowid)

        adapter_id = _insert_job("agent_adapter", f"intake:{req['request_key']}", 92.0)
        roster_id = _insert_job("agent_roster", f"intake:{req['request_key']}:roster", 88.0, depends_on=adapter_id)
        spatial_id = _insert_job("agent_spatial", f"intake:{req['request_key']}:spatial", 86.0, depends_on=adapter_id)
        conn.commit()
        return [adapter_id, roster_id, spatial_id]
    finally:
        conn.close()


def _count_queued_jobs(db_path: Path) -> int:
    if not db_path.exists():
        return 0
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=3.0)
    try:
        has_tbl = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='agent_jobs'").fetchone()
        if not has_tbl:
            return 0
        return int(conn.execute("SELECT COUNT(*) FROM agent_jobs WHERE status='queued'").fetchone()[0])
    finally:
        conn.close()


def _run_swarm_batch(ctrl: Dict[str, Any], state: Dict[str, Any]) -> bool:
    limit = max(1, int(ctrl.get("max_jobs_per_cycle") or 3))
    profile = str(ctrl.get("profile") or "desktop")
    cmd = [
        sys.executable, "-m", "civicpulse.cli", "agent",
        "--component", "all",
        "--limit", str(limit),
        "--profile", profile,
    ]
    state["status"] = "TRIGGERING_SWARM"
    state["last_trigger_at"] = _now_iso()
    _log_event(state, "INFO", f"Triggering swarm orchestrator: {' '.join(cmd)}")
    save_state(state)

    proc = subprocess.run(cmd, cwd=str(REPO_ROOT), capture_output=True, text=True)
    tail = (proc.stdout or proc.stderr or "").strip().splitlines()[-1:] or ["no output"]
    if proc.returncode == 0:
        _log_event(state, "OK", f"Swarm batch finished: {tail[0][:180]}")
        if ctrl.get("auto_export_after_swarm"):
            exp = subprocess.run(
                [sys.executable, "-m", "civicpulse.cli", "export"],
                cwd=str(REPO_ROOT),
                capture_output=True,
                text=True,
            )
            _log_event(state, "INFO" if exp.returncode == 0 else "WARN", f"Post-swarm export rc={exp.returncode}")
        return True

    _log_event(state, "ERROR", f"Swarm batch failed (rc={proc.returncode}): {tail[0][:180]}")
    return False


def run_cycle(db_path: Path, state: Dict[str, Any]) -> Dict[str, Any]:
    ctrl = load_control()
    if not ctrl.get("enabled"):
        state["status"] = "PAUSED"
        state["last_summary"] = "Poller is OFF (enable via Ops Console or build/ops_control.json)"
        save_state(state)
        return ctrl

    state["status"] = "POLLING"
    state["last_poll_at"] = _now_iso()
    save_state(state)

    seen = set(state.get("seen_request_keys") or [])
    requests_found = _poll_intake_sources(ctrl, state)
    new_enqueued = 0

    for req in requests_found:
        rkey = req["request_key"]
        if rkey in seen:
            continue
        job_ids = _enqueue_onboarding_swarm(db_path, req)
        seen.add(rkey)
        new_enqueued += 1
        _log_event(
            state,
            "INFO",
            f"New location request '{req['jurisdiction_name']}' ({req['source']}) -> enqueued jobs {job_ids}",
        )

    state["seen_request_keys"] = sorted(seen)
    queued_count = _count_queued_jobs(db_path)

    should_trigger = bool(ctrl.get("auto_trigger_swarms")) and (
        new_enqueued > 0 or (bool(ctrl.get("poll_queued_agent_jobs")) and queued_count > 0)
    )

    if should_trigger:
        _run_swarm_batch(ctrl, state)
        state["last_summary"] = f"Triggered swarm (new_requests={new_enqueued}, queued_before={queued_count})"
    else:
        state["last_summary"] = f"Idle poll clean (new_requests={new_enqueued}, queued_jobs={queued_count})"

    state["status"] = "ACTIVE"
    save_state(state)
    return ctrl


def main() -> None:
    parser = argparse.ArgumentParser(description="CivicPulse local site-intake & swarm auto-poller.")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--once", action="store_true", help="Run one poll cycle and exit (Task Scheduler mode).")
    args = parser.parse_args()

    state = load_state()
    _log_event(state, "INFO", f"Ops Poller started (mode={'once' if args.once else 'daemon'})")
    save_state(state)

    if args.once:
        run_cycle(args.db, state)
        return

    try:
        while True:
            ctrl = run_cycle(args.db, state)
            sleep_sec = max(10, int(ctrl.get("poll_interval_sec") or 60))
            for _ in range(sleep_sec):
                time.sleep(1)
                # Wake early if user toggles ON or drops a simulated request
                if PENDING_SIM_PATH.exists():
                    break
    except KeyboardInterrupt:
        state["status"] = "STOPPED"
        _log_event(state, "INFO", "Ops Poller stopped by operator.")
        save_state(state)


if __name__ == "__main__":
    main()
