"""Unattended Health Monitor & Dead-Man's Switch Alerting (civicpulse/pipeline/health_monitor.py).

Evaluates pipeline freshness, parity quarantine status, and portal circuit-breakers,
publishes `public/data/health_status.json` (served by Cloudflare Pages `/api/health`),
and optionally pings:
  - CIVICPULSE_HEARTBEAT_URL (Healthchecks.io compatible: `<url>` on OK, `<url>/fail` on error)
  - CIVICPULSE_ALERT_WEBHOOK_URL (Slack/Discord/ntfy/generic JSON POST, fired ONLY on issues)
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import requests

from civicpulse.agents.flash_fallback import get_env_with_windows_user_fallback


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def evaluate_health(
    *,
    db_path: Path = Path("core_civic.db"),
    data_dir: Path = Path("public/data"),
    triage_path: Path = Path("build/last_triage_report.json"),
    max_stale_hours: float = 36.0,
) -> Dict[str, Any]:
    now = _utc_now()
    issues: List[str] = []
    warnings: List[str] = []

    # 1. Directory freshness & coverage tiers
    dir_path = data_dir / "directory.json"
    age_hours: Optional[float] = None
    active_count = 0
    zero_event_active: List[str] = []
    if dir_path.exists():
        mtime = datetime.fromtimestamp(dir_path.stat().st_mtime, tz=timezone.utc)
        age_hours = round((now - mtime).total_seconds() / 3600.0, 2)
        if age_hours > max_stale_hours:
            issues.append(f"stale_export:{age_hours}h>{max_stale_hours}h")
        try:
            d = json.loads(dir_path.read_text(encoding="utf-8"))
            jurs = d.get("jurisdictions", d) if isinstance(d, dict) else d
            for j in jurs:
                if str(j.get("status") or "").lower() == "active":
                    active_count += 1
                    if int(j.get("event_count") or 0) == 0:
                        zero_event_active.append(str(j.get("name") or j.get("ocd_division_id")))
        except Exception as exc:
            issues.append(f"directory_parse_error:{exc}")
    else:
        issues.append("missing_directory_json")

    if zero_event_active:
        warnings.append(f"zero_event_active_cities:{len(zero_event_active)}")

    # 2. Parity quarantine status
    parity_path = data_dir / "parity_report.json"
    quarantined_count = 0
    open_gaps = 0
    if parity_path.exists():
        try:
            p = json.loads(parity_path.read_text(encoding="utf-8"))
            dl_sum = p.get("dual_layer_summary") or {}
            quarantined_count = int(dl_sum.get("quarantined_count") or 0)
            open_gaps = int(dl_sum.get("open_gap_tickets") or 0)
            if quarantined_count > 0:
                issues.append(f"quarantined_jurisdictions:{quarantined_count}")
        except Exception as exc:
            issues.append(f"parity_parse_error:{exc}")

    # 3. Failing portals (circuit-breaker open)
    failing_portals: List[str] = []
    if db_path.exists():
        try:
            conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=3.0)
            cols = {r[1] for r in conn.execute("PRAGMA table_info(jurisdictions)").fetchall()}
            if "consecutive_failures" in cols:
                rows = conn.execute(
                    "SELECT name, consecutive_failures FROM jurisdictions "
                    "WHERE status = 'active' AND COALESCE(consecutive_failures, 0) >= 3"
                ).fetchall()
                failing_portals = [f"{r[0]} ({r[1]}x)" for r in rows]
                if failing_portals:
                    warnings.append(f"circuit_open_portals:{len(failing_portals)}")
            conn.close()
        except Exception:
            pass

    # 4. Last triage report summary
    triage_enqueued = 0
    triage_healed = 0
    if triage_path.exists():
        try:
            tr = json.loads(triage_path.read_text(encoding="utf-8"))
            triage_enqueued = int(tr.get("enqueued_count") or 0)
            triage_healed = int(tr.get("auto_healed_count") or 0)
        except Exception:
            pass

    healthy = len(issues) == 0
    return {
        "healthy": healthy,
        "status": "ok" if healthy else "degraded",
        "checked_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "max_stale_hours": max_stale_hours,
        "export_age_hours": age_hours,
        "active_jurisdictions": active_count,
        "quarantined_count": quarantined_count,
        "open_gap_tickets": open_gaps,
        "zero_event_active_count": len(zero_event_active),
        "zero_event_active": zero_event_active,
        "circuit_open_portals": failing_portals,
        "last_triage_enqueued": triage_enqueued,
        "last_triage_auto_healed": triage_healed,
        "issues": issues,
        "warnings": warnings,
    }


def dispatch_notifications(
    report: Dict[str, Any],
    *,
    heartbeat_url: Optional[str] = None,
    webhook_url: Optional[str] = None,
    timeout: float = 8.0,
) -> Dict[str, Any]:
    hb = (heartbeat_url if heartbeat_url is not None else get_env_with_windows_user_fallback("CIVICPULSE_HEARTBEAT_URL")).strip().rstrip("/")
    wh = (webhook_url if webhook_url is not None else get_env_with_windows_user_fallback("CIVICPULSE_ALERT_WEBHOOK_URL")).strip()
    out: Dict[str, Any] = {"heartbeat_sent": False, "webhook_sent": False}

    if hb:
        target = hb if report.get("healthy") else f"{hb}/fail"
        try:
            requests.post(
                target,
                data=json.dumps(report),
                headers={"Content-Type": "application/json"},
                timeout=timeout,
            )
            out["heartbeat_sent"] = True
        except Exception as exc:
            out["heartbeat_error"] = str(exc)[:120]

    # Exception-only alerting: only fire webhook when unhealthy
    if wh and not report.get("healthy"):
        text = (
            f"[CivicPulse ALERT] Status={report['status']} | "
            f"Issues={', '.join(report.get('issues') or [])} | "
            f"Active={report.get('active_jurisdictions')} | Quarantined={report.get('quarantined_count')}"
        )
        try:
            if "ntfy.sh/" in wh.lower():
                requests.post(
                    wh,
                    data=text.encode("utf-8"),
                    headers={"Title": "CivicPulse Alert", "Priority": "high", "Tags": "warning"},
                    timeout=timeout,
                )
            else:
                requests.post(
                    wh,
                    json={"text": text, "content": text, "report": report},
                    timeout=timeout,
                )
            out["webhook_sent"] = True
        except Exception as exc:
            out["webhook_error"] = str(exc)[:120]

    return out


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Evaluate CivicPulse health and send Dead-Man's Switch alerts.")
    parser.add_argument("--db", type=Path, default=Path("core_civic.db"))
    parser.add_argument("--data-dir", type=Path, default=Path("public/data"))
    parser.add_argument("--out", type=Path, default=Path("public/data/health_status.json"))
    parser.add_argument("--max-stale-hours", type=float, default=36.0)
    parser.add_argument("--notify", action="store_true", help="Send heartbeat / alert webhook if env vars are set")
    args = parser.parse_args(argv)

    report = evaluate_health(
        db_path=args.db,
        data_dir=args.data_dir,
        max_stale_hours=args.max_stale_hours,
    )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    notif = dispatch_notifications(report) if args.notify else {}
    print(
        f"[HEALTH] status={report['status']} | active={report['active_jurisdictions']} | "
        f"quarantined={report['quarantined_count']} | age={report['export_age_hours']}h | "
        f"issues={report['issues']} | notify={notif}"
    )
    return 0 if report["healthy"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
