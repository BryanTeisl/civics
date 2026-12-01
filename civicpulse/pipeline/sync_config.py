"""Declarative Config Synchronizer (civicpulse/pipeline/sync_config.py).

Applies version-controlled `config/jurisdictions.json` (durable vendor tenants,
portal URLs, official domains, and vendor adapters like `diligent`) and optional
`config/rosters/verified_overrides.json` idempotently into SQLite.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path
from typing import Any, Dict, Optional

from civicpulse.pipeline.link_health import ensure_health_schema


def _resolve_jurisdiction_id(conn: sqlite3.Connection, cfg_entry: Dict[str, Any]) -> Optional[str]:
    jid = cfg_entry.get("ocd_division_id")
    if jid:
        row = conn.execute("SELECT ocd_division_id FROM jurisdictions WHERE ocd_division_id = ?", (jid,)).fetchone()
        if row:
            return row[0]
    match_like = cfg_entry.get("match_name_like")
    if match_like:
        row = conn.execute(
            "SELECT ocd_division_id FROM jurisdictions WHERE status = 'active' AND name LIKE ? LIMIT 1",
            (match_like,),
        ).fetchone()
        if row:
            return row[0]
    return None


def sync_declarative_config(
    db_path: Path = Path("core_civic.db"),
    jurisdictions_cfg_path: Path = Path("config/jurisdictions.json"),
    rosters_cfg_path: Path = Path("config/rosters/verified_overrides.json"),
    apply_rosters: bool = False,
    update_adapters: bool = True,
) -> Dict[str, Any]:
    conn = sqlite3.connect(db_path)
    ensure_health_schema(conn)

    jcfg = json.loads(jurisdictions_cfg_path.read_text(encoding="utf-8"))
    jurs_updated = 0
    adapter_upgrades = []

    for entry in jcfg.get("jurisdictions") or []:
        jid = _resolve_jurisdiction_id(conn, entry)
        if not jid:
            continue
        cur_row = conn.execute(
            "SELECT adapter_type, portal_url FROM jurisdictions WHERE ocd_division_id = ?", (jid,)
        ).fetchone()
        cur_adapter = (cur_row[0] or "").lower() if cur_row else ""

        new_adapter = entry.get("adapter_type") or cur_adapter
        new_portal = entry.get("portal_url") or (cur_row[1] if cur_row else "")

        if update_adapters and (
            (cur_adapter == "gov_web" and new_adapter in ("diligent", "boarddocs", "civicclerk", "legistar", "primegov", "escribe"))
            or new_adapter == "diligent"
        ):
            conn.execute(
                """
                UPDATE jurisdictions
                SET adapter_type = ?,
                    portal_url = ?,
                    vendor_tenant = ?,
                    official_domain = ?
                WHERE ocd_division_id = ?
                """,
                (new_adapter, new_portal, entry.get("vendor_tenant", ""), entry.get("official_domain", ""), jid),
            )
            if cur_adapter != new_adapter:
                adapter_upgrades.append(f"{jid}: {cur_adapter} -> {new_adapter}")
        else:
            conn.execute(
                """
                UPDATE jurisdictions
                SET vendor_tenant = COALESCE(NULLIF(?, ''), vendor_tenant),
                    official_domain = COALESCE(NULLIF(?, ''), official_domain)
                WHERE ocd_division_id = ?
                """,
                (entry.get("vendor_tenant", ""), entry.get("official_domain", ""), jid),
            )
        jurs_updated += 1

    rosters_upserted = 0
    if apply_rosters and rosters_cfg_path.exists():
        rcfg = json.loads(rosters_cfg_path.read_text(encoding="utf-8"))
        ecols = {r[1] for r in conn.execute("PRAGMA table_info(entities)").fetchall()}
        has_email = "email" in ecols
        for block in rcfg.get("rosters") or []:
            jm = block["jurisdiction_match"]
            if jm.startswith("%"):
                r = conn.execute(
                    "SELECT ocd_division_id FROM jurisdictions WHERE status = 'active' AND name LIKE ? LIMIT 1",
                    (jm,),
                ).fetchone()
            else:
                r = conn.execute(
                    "SELECT ocd_division_id FROM jurisdictions WHERE ocd_division_id = ? LIMIT 1",
                    (jm,),
                ).fetchone()
            if not r:
                continue
            jid = r[0]
            url = block.get("official_url", "")
            for mem in block.get("members") or []:
                if has_email:
                    conn.execute(
                        """
                        INSERT INTO entities (ocd_person_id, jurisdiction_id, name, entity_type, role, district, email, website_url, active)
                        VALUES (?, ?, ?, 'legislator', ?, ?, ?, ?, 1)
                        ON CONFLICT(ocd_person_id) DO UPDATE SET
                          name = excluded.name,
                          role = excluded.role,
                          district = excluded.district,
                          email = COALESCE(NULLIF(excluded.email, ''), entities.email),
                          website_url = COALESCE(NULLIF(excluded.website_url, ''), entities.website_url),
                          active = 1
                        """,
                        (mem["id"], jid, mem["name"], mem["role"], mem["district"], mem.get("email", ""), url),
                    )
                else:
                    conn.execute(
                        """
                        INSERT INTO entities (ocd_person_id, jurisdiction_id, name, entity_type, role, district, website_url, active)
                        VALUES (?, ?, ?, 'legislator', ?, ?, ?, 1)
                        ON CONFLICT(ocd_person_id) DO UPDATE SET
                          name = excluded.name,
                          role = excluded.role,
                          district = excluded.district,
                          website_url = COALESCE(NULLIF(excluded.website_url, ''), entities.website_url),
                          active = 1
                        """,
                        (mem["id"], jid, mem["name"], mem["role"], mem["district"], url),
                    )
                rosters_upserted += 1

    conn.commit()
    conn.close()
    return {
        "jurisdictions_synced": jurs_updated,
        "adapter_upgrades": adapter_upgrades,
        "rosters_upserted": rosters_upserted,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Apply declarative CivicPulse jurisdiction & roster config")
    parser.add_argument("--db", default="core_civic.db")
    parser.add_argument("--config", default="config/jurisdictions.json")
    parser.add_argument("--rosters", default="config/rosters/verified_overrides.json")
    parser.add_argument("--apply-rosters", action="store_true")
    args = parser.parse_args()
    res = sync_declarative_config(
        Path(args.db), Path(args.config), Path(args.rosters), apply_rosters=args.apply_rosters
    )
    print("[SYNC-CONFIG]", json.dumps(res, indent=2))


if __name__ == "__main__":
    main()
