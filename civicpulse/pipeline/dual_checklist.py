from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from civicpulse.agents.job_queue import QueueValuationInputs, enqueue_job, score_job_priority
from civicpulse.pipeline.parity_audit import audit_feature_parity, district_exemption_reason
from civicpulse.pipeline.validators import (
    clean_person_name,
    is_hard_synthetic_name,
    is_high_risk_name,
    validate_seat_count,
)

COLORADO_BBOX = (-109.1, 36.9, -102.0, 41.1)


def _jur_filename(jurisdiction_id: str) -> str:
    slug = jurisdiction_id.replace("ocd-division/", "")
    slug = slug.replace("/", "__").replace(":", "_")
    return f"{slug}.json"


def _iter_coords(geom: Dict[str, Any]):
    gtype = geom.get("type")
    coords = geom.get("coordinates") or []
    if gtype == "Polygon":
        for ring in coords:
            for pt in ring:
                yield pt
    elif gtype == "MultiPolygon":
        for poly in coords:
            for ring in poly:
                for pt in ring:
                    yield pt


def _in_colorado_bbox(geom: Dict[str, Any]) -> bool:
    min_lon, min_lat, max_lon, max_lat = COLORADO_BBOX
    saw_pt = False
    for pt in _iter_coords(geom):
        if not isinstance(pt, (list, tuple)) or len(pt) < 2:
            return False
        lon, lat = float(pt[0]), float(pt[1])
        saw_pt = True
        if not (min_lon <= lon <= max_lon and min_lat <= lat <= max_lat):
            return False
    return saw_pt


_ROMAN_TO_ARABIC = {
    "i": "1", "ii": "2", "iii": "3", "iv": "4", "v": "5", "vi": "6",
    "vii": "7", "viii": "8", "ix": "9", "x": "10", "xi": "11", "xii": "12",
}


def _norm_district_label(val: Optional[str]) -> str:
    s = (val or "").strip().lower()
    if not s:
        return ""
    for prefix in ("ward ", "district ", "dist ", "council district "):
        if s.startswith(prefix):
            s = s[len(prefix):].strip()
            break
    return _ROMAN_TO_ARABIC.get(s, s)


def _load_json_safe(path: Path) -> Any:
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def build_dual_layer_report(
    db_path: Path,
    public_dir: Path,
    queue_path: Optional[Path] = None,
    enqueue_agent_jobs: bool = True,
    staging_data_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """
    Runs the base parity audit and enriches every active jurisdiction with:
      - internal_gate: 6-component deterministic QA checks + critical_failed list
      - public_coverage: sanitized user-facing trust badges & account-free intake metadata
    Writes public/data/parity_report.json, logs/agent_queue.json, and (optionally)
    enqueues prioritized gap jobs into SQLite `agent_jobs`.
    """
    base_report = audit_feature_parity(db_path, public_dir)
    now_dt = datetime.now(timezone.utc)
    now_iso = now_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    cutoff_90d = (now_dt - timedelta(days=90)).strftime("%Y-%m-%d")
    cutoff_60d_ahead = (now_dt + timedelta(days=60)).strftime("%Y-%m-%d")
    today_iso = now_dt.strftime("%Y-%m-%d")

    data_dir = public_dir / "data"
    boundaries = _load_json_safe(public_dir / "geo" / "boundaries.geojson") or {}
    link_health = _load_json_safe(data_dir / "link_health_report.json") or {}
    upcoming_raw = _load_json_safe(data_dir / "upcoming_meetings.json")
    previews_raw = _load_json_safe(data_dir / "agenda_previews.json")

    ward_map_needed_jids: set[str] = set()
    geo_districts: Dict[str, Dict[str, Any]] = {}
    district_features = list(boundaries.get("features") or [])
    districts_dir = public_dir / "geo" / "districts"
    if districts_dir.exists():
        for df in sorted(districts_dir.glob("*.geojson")):
            ddoc = _load_json_safe(df) or {}
            doc_warn = bool(ddoc.get("needs_ward_map") or ddoc.get("fallback") == "municipal_boundary")
            for feat in (ddoc.get("features") or []):
                fprops = feat.get("properties") or {}
                fparent = (
                    fprops.get("parent_ocd_id")
                    or fprops.get("parent_division_id")
                    or fprops.get("parent_id")
                    or fprops.get("jurisdiction_id")
                    or fprops.get("city_ocd_id")
                )
                if doc_warn and fparent:
                    ward_map_needed_jids.add(str(fparent))
                district_features.append(feat)

    seen_geo_keys: set[tuple[str, str]] = set()
    for feat in district_features:
        props = feat.get("properties") or {}
        parent = (
            props.get("parent_ocd_id")
            or props.get("parent_division_id")
            or props.get("parent_id")
            or props.get("jurisdiction_id")
            or props.get("city_ocd_id")
        )
        if not parent:
            continue
        label = (
            props.get("district")
            or props.get("district_label")
            or props.get("ward")
            or props.get("name")
            or ""
        )
        norm_lbl = _norm_district_label(str(label))
        if props.get("needs_ward_map") or props.get("boundary_fallback") == "municipal_boundary":
            ward_map_needed_jids.add(str(parent))
        dedupe_key = (str(parent), norm_lbl or str(len(seen_geo_keys)))
        if dedupe_key in seen_geo_keys:
            continue
        seen_geo_keys.add(dedupe_key)
        entry = geo_districts.setdefault(str(parent), {"labels": set(), "bbox_ok": True, "count": 0})
        entry["count"] += 1
        if norm_lbl:
            entry["labels"].add(norm_lbl)
        if not _in_colorado_bbox(feat.get("geometry") or {}):
            entry["bbox_ok"] = False

    health_by_jur: Dict[str, Dict[str, Any]] = {}
    probe_list = (
        (link_health.get("live_probe") or {}).get("portals")
        or (link_health.get("live_probe") or {}).get("jurisdictions")
        or link_health.get("jurisdictions")
        or []
    )
    for item in probe_list:
        if isinstance(item, dict) and item.get("jurisdiction_id"):
            health_by_jur[item["jurisdiction_id"]] = item

    upcoming_list = upcoming_raw if isinstance(upcoming_raw, list) else (upcoming_raw or {}).get("meetings", [])
    upcoming_by_jur: Dict[str, List[Dict[str, Any]]] = {}
    for m in upcoming_list or []:
        jid = m.get("jurisdiction_id")
        if jid:
            upcoming_by_jur.setdefault(jid, []).append(m)

    preview_list = previews_raw if isinstance(previews_raw, list) else (previews_raw or {}).get("previews", [])
    previews_by_jur: Dict[str, List[Dict[str, Any]]] = {}
    for p in preview_list or []:
        jid = p.get("jurisdiction_id")
        if jid:
            previews_by_jur.setdefault(jid, []).append(p)

    embed_exists = (public_dir / "embed.html").exists()

    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    gap_tickets: List[Dict[str, Any]] = []
    dual_jurisdictions: Dict[str, Dict[str, Any]] = {}

    try:
        jurs = conn.execute(
            "SELECT * FROM jurisdictions WHERE status = 'active' ORDER BY name"
        ).fetchall()

        for j in jurs:
            jid = j["ocd_division_id"]
            jname = j["name"]
            level = j["level"] or ""
            adapter = (j["adapter_type"] or "").lower()

            # 1. Spatial Boundaries & Wards
            exempt_reason = district_exemption_reason(jid, level, jname)
            ginfo = geo_districts.get(jid)
            active_ents = conn.execute(
                "SELECT ocd_person_id, name, district FROM entities WHERE jurisdiction_id = ? AND active = 1",
                (jid,),
            ).fetchall()
            sql_districts = {
                _norm_district_label(r["district"])
                for r in active_ents
                if r["district"] and "at-large" not in (r["district"] or "").lower()
            }

            if exempt_reason:
                c_spatial = {"status": "exempt", "severity": "info", "recommended_agent": None, "detail": exempt_reason}
            elif not ginfo or ginfo["count"] < 2:
                c_spatial = {
                    "status": "fail",
                    "severity": "warning",
                    "recommended_agent": "spatial",
                    "detail": f"Missing council district polygons (found {ginfo['count'] if ginfo else 0}, need >=2).",
                }
            elif not ginfo["bbox_ok"]:
                c_spatial = {
                    "status": "fail",
                    "severity": "critical",
                    "recommended_agent": "spatial",
                    "detail": "GeoJSON polygon outside Colorado bounding box.",
                }
            elif sql_districts and not sql_districts.issubset(ginfo["labels"]):
                missing = sorted(sql_districts - ginfo["labels"])
                c_spatial = {
                    "status": "fail",
                    "severity": "critical",
                    "recommended_agent": "spatial",
                    "detail": f"GeoJSON district key mismatch for SQLite districts: {missing}",
                }
            else:
                c_spatial = {
                    "status": "pass",
                    "severity": "info",
                    "recommended_agent": None,
                    "detail": f"{ginfo['count']} verified district polygons.",
                }

            # 2. Elected Roster & Contacts (3-tier risk model)
            names = [r["name"] or "" for r in active_ents]
            hard_bad = [n for n in names if is_hard_synthetic_name(n)]
            watchlist_hits = [n for n in names if is_high_risk_name(n)]
            cleaned_keys = [clean_person_name(n).lower() for n in names]
            dupes = len(cleaned_keys) - len(set(cleaned_keys))
            seat_check = validate_seat_count(len(names), min_seats=3, max_seats=15)

            if hard_bad or len(watchlist_hits) >= 2:
                c_roster = {
                    "status": "fail",
                    "severity": "critical",
                    "recommended_agent": "roster",
                    "detail": f"Synthetic/watchlist cluster detected: {hard_bad or watchlist_hits}",
                }
            elif dupes > 0 or not seat_check.ok:
                c_roster = {
                    "status": "fail",
                    "severity": "critical",
                    "recommended_agent": "roster",
                    "detail": f"Roster integrity issue (dupes={dupes}, {seat_check.reason or 'ok'}).",
                }
            elif watchlist_hits:
                c_roster = {
                    "status": "warn",
                    "severity": "warning",
                    "recommended_agent": None,
                    "detail": f"Common-name spot-check notice: {watchlist_hits}",
                }
            else:
                c_roster = {
                    "status": "pass",
                    "severity": "info",
                    "recommended_agent": None,
                    "detail": f"{len(names)} verified active officials.",
                }

            # 3. Meeting & Document Feed
            recent_docs = conn.execute(
                "SELECT COUNT(*) FROM documents WHERE jurisdiction_id = ? AND meeting_date >= ?",
                (jid, cutoff_90d),
            ).fetchone()[0]
            hprobe = health_by_jur.get(jid) or {}
            hstatus = (hprobe.get("health_status") or "healthy").lower()
            if hstatus in ("degraded", "failing", "circuit_open", "unhealthy"):
                c_feed = {
                    "status": "fail",
                    "severity": "warning",
                    "recommended_agent": "adapter",
                    "detail": f"Portal health={hstatus} (HTTP {hprobe.get('http_code')}).",
                }
            elif recent_docs == 0:
                c_feed = {
                    "status": "warn",
                    "severity": "warning",
                    "recommended_agent": "adapter",
                    "detail": "Zero documents ingested in the last 90 days.",
                }
            else:
                c_feed = {
                    "status": "pass",
                    "severity": "info",
                    "recommended_agent": None,
                    "detail": f"{recent_docs} docs in last 90d ({adapter}).",
                }

            # 4. Votes, Quotes & Impact Scores
            ev_count = conn.execute("SELECT COUNT(*) FROM events WHERE jurisdiction_id = ?", (jid,)).fetchone()[0]
            null_src_events = conn.execute(
                "SELECT COUNT(*) FROM events WHERE jurisdiction_id = ? AND (source_url IS NULL OR TRIM(source_url) = '')",
                (jid,),
            ).fetchone()[0]
            orphan_votes = conn.execute(
                """
                SELECT COUNT(*) FROM entity_actions ea
                JOIN events e ON e.event_id = ea.event_id
                LEFT JOIN entities ent ON ent.ocd_person_id = ea.entity_id
                WHERE e.jurisdiction_id = ? AND ent.ocd_person_id IS NULL
                """,
                (jid,),
            ).fetchone()[0]
            vote_count = conn.execute(
                """
                SELECT COUNT(*) FROM entity_actions ea
                JOIN events e ON e.event_id = ea.event_id
                WHERE e.jurisdiction_id = ?
                """,
                (jid,),
            ).fetchone()[0]

            if orphan_votes > 0:
                c_votes = {
                    "status": "fail",
                    "severity": "critical",
                    "recommended_agent": "votes",
                    "detail": f"{orphan_votes} vote action(s) linked to missing entity rows.",
                }
            elif null_src_events > 0:
                c_votes = {
                    "status": "warn",
                    "severity": "warning",
                    "recommended_agent": "votes",
                    "detail": f"{null_src_events} event(s) missing source_url.",
                }
            elif ev_count == 0:
                c_votes = {
                    "status": "warn",
                    "severity": "info",
                    "recommended_agent": "votes",
                    "detail": "No extracted vote events yet (voice-vote or pending ingestion).",
                }
            else:
                c_votes = {
                    "status": "pass",
                    "severity": "info",
                    "recommended_agent": None,
                    "detail": f"{ev_count} events, {vote_count} individual roll-call votes.",
                }

            # 5. Before-the-Vote Previews (60-day window)
            j_upcoming = [
                m for m in upcoming_by_jur.get(jid, [])
                if today_iso <= str(m.get("meeting_date") or m.get("date") or "")[:10] <= cutoff_60d_ahead
            ]
            j_previews = previews_by_jur.get(jid, [])
            if j_previews:
                c_preview = {
                    "status": "pass",
                    "severity": "info",
                    "recommended_agent": None,
                    "detail": f"{len(j_previews)} agenda preview(s), {len(j_upcoming)} meetings in 60d window.",
                }
            elif j_upcoming:
                c_preview = {
                    "status": "warn",
                    "severity": "warning",
                    "recommended_agent": "briefing",
                    "detail": f"{len(j_upcoming)} upcoming meeting(s) in 60d window awaiting briefing.",
                }
            else:
                c_preview = {
                    "status": "pass",
                    "severity": "info",
                    "recommended_agent": None,
                    "detail": "No upcoming meetings inside 60d window.",
                }

            # 6. Lifecycles & Distribution
            shard_root = staging_data_dir if staging_data_dir is not None else data_dir
            shard_path = shard_root / _jur_filename(jid)
            shard_ok = shard_path.exists() and _load_json_safe(shard_path) is not None
            if not shard_ok:
                c_dist = {
                    "status": "fail",
                    "severity": "critical",
                    "recommended_agent": None,
                    "detail": f"Missing or invalid static shard: {shard_path.name}",
                }
            elif not embed_exists:
                c_dist = {
                    "status": "warn",
                    "severity": "warning",
                    "recommended_agent": None,
                    "detail": "public/embed.html missing.",
                }
            else:
                c_dist = {
                    "status": "pass",
                    "severity": "info",
                    "recommended_agent": None,
                    "detail": f"Shard {shard_path.name} and embed.html verified.",
                }

            if jid in ward_map_needed_jids and isinstance(c_spatial, dict):
                c_spatial = {
                    **c_spatial,
                    "status": "warn",
                    "severity": "warn",
                    "detail": (c_spatial.get("detail") or "Municipal boundary fallback active") + " [needs_ward_map]",
                }
            components = {
                "spatial_boundaries": c_spatial,
                "elected_roster": c_roster,
                "meeting_feed": c_feed,
                "votes_and_impact": c_votes,
                "before_the_vote": c_preview,
                "lifecycles_and_distribution": c_dist,
            }
            critical_failures = [
                k for k, v in components.items()
                if v["status"] == "fail" and v["severity"] == "critical"
            ]

            for comp_name, comp_val in components.items():
                if comp_val["status"] in ("fail", "warn") and comp_val.get("recommended_agent"):
                    ticket = {
                        "jurisdiction_id": jid,
                        "jurisdiction_name": jname,
                        "component": comp_name,
                        "severity": comp_val["severity"],
                        "recommended_agent": comp_val["recommended_agent"],
                        "detail": comp_val["detail"],
                        "detected_at": now_iso,
                    }
                    gap_tickets.append(ticket)

            if c_spatial["status"] == "pass":
                district_badge = "Exact District Lookup"
            elif c_spatial["status"] == "exempt":
                district_badge = "At-Large / Countywide"
            else:
                district_badge = "Citywide Lookup Only"

            if vote_count > 0:
                votes_badge = "Auditable Roll Calls"
            elif ev_count > 0:
                votes_badge = "Voice-Vote Council — individual roll calls not published by city"
            else:
                votes_badge = "Ingestion Pending"

            roster_badge = (
                "Verified Official Roster" if c_roster["status"] in ("pass", "warn")
                else "Roster Under Review"
            )

            last_synced_raw = j["last_polled_at"] if "last_polled_at" in j.keys() else now_iso
            dual_jurisdictions[jid] = {
                "jurisdiction_id": jid,
                "name": jname,
                "shard_file": _jur_filename(jid),
                "internal_gate": {
                    "passed": len(critical_failures) == 0,
                    "critical_failed": critical_failures,
                    "components": components,
                },
                "public_coverage": {
                    "roster_badge": roster_badge,
                    "district_badge": district_badge,
                    "votes_badge": votes_badge,
                    "last_synced": (last_synced_raw or now_iso)[:10],
                    "intake_payload": {
                        "requestType": "data_fix",
                        "jurisdictionId": jid,
                        "jurisdictionName": jname,
                        "component": "data_coverage",
                    },
                },
            }
    finally:
        conn.close()

    if enqueue_agent_jobs:
        comp_bonus = {"adapter": 20.0, "roster": 18.0, "spatial": 12.0, "votes": 8.0, "briefing": 5.0}
        for t in gap_tickets:
            base_prio = score_job_priority(
                QueueValuationInputs(
                    open_intake_requests=2 if t["severity"] == "critical" else 0,
                    doc_category="structural_gap",
                )
            )
            prio = min(100.0, round(base_prio + comp_bonus.get(t["recommended_agent"], 0.0), 2))
            enqueue_job(
                db_path,
                job_type=f"agent_{t['recommended_agent']}",
                jurisdiction_id=t["jurisdiction_id"],
                target_ref=f"gap:{t['component']}",
                priority_score=prio,
                payload=t,
            )

    base_report["dual_layer_generated_at"] = now_iso
    base_report["dual_layer_summary"] = {
        "total_active": len(dual_jurisdictions),
        "internal_gate_passed": sum(1 for v in dual_jurisdictions.values() if v["internal_gate"]["passed"]),
        "quarantined_count": sum(1 for v in dual_jurisdictions.values() if not v["internal_gate"]["passed"]),
        "open_gap_tickets": len(gap_tickets),
    }
    base_report["dual_layer"] = dual_jurisdictions

    out_report = data_dir / "parity_report.json"
    out_report.parent.mkdir(parents=True, exist_ok=True)
    out_report.write_text(json.dumps(base_report, indent=2), encoding="utf-8")

    if queue_path is not None:
        queue_path.parent.mkdir(parents=True, exist_ok=True)
        queue_path.write_text(
            json.dumps({"generated_at": now_iso, "tickets": gap_tickets}, indent=2),
            encoding="utf-8",
        )

    return base_report


def _safe_copy_file(src: Path, dst: Path, attempts: int = 6) -> None:
    """Windows-safe atomic copy that survives transient WinError 1224/32/5 reader locks
    (e.g., Windows Defender, OneDrive, or local dashboard reading public/data/*.json).
    """
    payload = src.read_bytes()
    tmp_path = dst.with_name(f".{dst.name}.{os.getpid()}.tmp")
    last_exc: Optional[Exception] = None
    try:
        for attempt in range(1, attempts + 1):
            try:
                tmp_path.write_bytes(payload)
                os.replace(tmp_path, dst)
                return
            except (PermissionError, OSError) as exc:
                last_exc = exc
                winerr = getattr(exc, "winerror", None)
                if winerr not in (5, 32, 1224, None) and attempt >= 2:
                    raise
                time.sleep(0.15 * attempt)
        # Final fallback: write in-place if atomic replace remained locked
        try:
            dst.write_bytes(payload)
            return
        except Exception:
            if last_exc is not None:
                raise last_exc
            raise
    finally:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass


def apply_quarantine_gate(
    staging_data_dir: Path,
    live_data_dir: Path,
    dual_report: Dict[str, Any],
) -> Dict[str, List[str]]:
    """
    Promotes passing jurisdiction shards from staging_data_dir -> live_data_dir.
    Quarantines any jurisdiction failing a critical internal_gate check so the
    last-known-good shard in live_data_dir is preserved untouched.
    """
    live_data_dir.mkdir(parents=True, exist_ok=True)
    promoted: List[str] = []
    quarantined: List[str] = []

    dual = dual_report.get("dual_layer") or {}
    for jid, info in dual.items():
        fname = info["shard_file"]
        staged_file = staging_data_dir / fname
        live_file = live_data_dir / fname
        if not info["internal_gate"]["passed"]:
            quarantined.append(jid)
            continue
        if staged_file.exists():
            _safe_copy_file(staged_file, live_file)
            promoted.append(jid)

    known_shards = {info["shard_file"] for info in dual.values()}
    if staging_data_dir.exists():
        for f in staging_data_dir.glob("*.json"):
            if f.name not in known_shards:
                _safe_copy_file(f, live_data_dir / f.name)

    return {"promoted": promoted, "quarantined": quarantined}


def main() -> None:
    parser = argparse.ArgumentParser(description="Build Dual-Layer Parity Report & Enqueue Agent Gaps")
    parser.add_argument("--db", default="core_civic.db")
    parser.add_argument("--public-dir", default="public")
    parser.add_argument("--queue-out", default="logs/agent_queue.json")
    parser.add_argument("--no-db-queue", action="store_true", help="Do not write tickets into agent_jobs table")
    parser.add_argument("--staging-data", default=None, help="Audit staged shards and promote only passing ones to public/data")
    parser.add_argument("--strict-gate", action="store_true", help="Exit non-zero if any critical gate fails")
    args = parser.parse_args()

    staging_dir = Path(args.staging_data) if args.staging_data else None
    rep = build_dual_layer_report(
        Path(args.db),
        Path(args.public_dir),
        queue_path=Path(args.queue_out),
        enqueue_agent_jobs=not args.no_db_queue,
        staging_data_dir=staging_dir,
    )
    if staging_dir is not None:
        gate_res = apply_quarantine_gate(staging_dir, Path(args.public_dir) / "data", rep)
        print(f"[QUARANTINE-GATE] promoted={len(gate_res['promoted'])}, quarantined={gate_res['quarantined']}")
    summary = rep["dual_layer_summary"]
    print(f"[DUAL-PARITY] {json.dumps(summary)}")
    if args.strict_gate and summary["quarantined_count"] > 0:
        raise SystemExit(2)


if __name__ == "__main__":
    main()
