from __future__ import annotations

import json
import re
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urljoin

import requests

from civicpulse.adapters import ProbeResult, get_adapter
from civicpulse.config import SETTINGS
from civicpulse.db import get_connection, init_db


def _to_ascii(text: str) -> str:
    return unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode("ascii")


def _strip_governing_body(name: str) -> str:
    """Strips trailing governing-body suffixes while preserving place names like 'Cañon City' or 'Commerce City'."""
    s = _to_ascii(name).strip()
    s = re.sub(
        r"\s+(?:city\s+council|town\s+council|town\s+board|village\s+board|"
        r"board\s+of\s+(?:county\s+commissioners|commissioners|education|trustees)|"
        r"county\s+commissioners|council|trustees|municipality)\s*$",
        "",
        s,
        flags=re.IGNORECASE,
    )
    s = re.sub(r"\s+(?:county|school\s+district)\s*$", "", s, flags=re.IGNORECASE)
    s = re.sub(r"^(?:city|town|village)\s+of\s+", "", s, flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", s).strip()


def slugify_place(name: str) -> str:
    place = _strip_governing_body(name).lower()
    cleaned = re.sub(r"[^a-z0-9]+", "_", place).strip("_")
    if cleaned:
        return cleaned
    return re.sub(r"[^a-z0-9]+", "_", _to_ascii(name).lower()).strip("_")


def build_ocd_id(place_name: str, state_abbr: str, level: str = "city") -> str:
    st = state_abbr.strip().lower()
    slug = slugify_place(place_name)
    if level == "county":
        return f"ocd-division/country:us/state:{st}/county:{slug}"
    if level == "school_district":
        return f"ocd-division/country:us/state:{st}/school_district:{slug}"
    return f"ocd-division/country:us/state:{st}/place:{slug}"


def geocode_jurisdiction(query: str) -> Tuple[Optional[float], Optional[float]]:
    try:
        resp = requests.get(
            "https://nominatim.openstreetmap.org/search",
            params={"q": query, "format": "json", "limit": 1, "countrycodes": "us"},
            headers={"User-Agent": SETTINGS.user_agent},
            timeout=SETTINGS.request_timeout,
        )
        if resp.status_code == 200 and resp.json():
            hit = resp.json()[0]
            return float(hit["lat"]), float(hit["lon"])
    except Exception:
        pass
    return None, None


def candidate_slugs(place_name: str, state_abbr: str) -> List[str]:
    place = _strip_governing_body(place_name).lower()
    compact_full = re.sub(r"[^a-z0-9]", "", place)
    base_short = re.sub(r"\b(city|town|county|board|council|trustees|of|the)\b", "", place)
    compact_short = re.sub(r"[^a-z0-9]", "", base_short)
    st = state_abbr.strip().lower()
    roots = [r for r in dict.fromkeys([compact_full, compact_short]) if r]
    if not roots:
        return []
    out: List[str] = []
    for compact in roots:
        out.extend(
            [
                compact,
                f"{compact}{st}",
                f"cityof{compact}",
                f"townof{compact}",
                f"{compact}colorado" if st == "co" else f"{compact}{st}",
            ]
        )
    return list(dict.fromkeys(out))


def detect_adapter_for_url(portal_url: str) -> str:
    low = (portal_url or "").lower()
    if ".primegov.com" in low:
        return "primegov"
    if ".legistar.com" in low:
        return "legistar"
    if "civicclerk.com" in low:
        return "civicclerk"
    if "boarddocs.com" in low:
        return "boarddocs"
    if "granicus.com" in low:
        return "granicus"
    return "civicplus"


def probe_portal(portal_url: str, year: int, preferred_adapter: Optional[str] = None) -> ProbeResult:
    adapter_name = preferred_adapter or detect_adapter_for_url(portal_url)
    adapter = get_adapter(adapter_name)
    if not adapter:
        return ProbeResult(False, "ERR", 0, "Unknown adapter", "unclaimed", portal_url)

    res = adapter.health_check(portal_url, year)
    # If a generic civicplus page embeds a structured vendor portal link, follow it automatically
    if adapter_name == "civicplus" and res.ok:
        try:
            r = requests.get(portal_url, headers=SETTINGS.headers, timeout=SETTINGS.request_timeout)
            from bs4 import BeautifulSoup
            soup = BeautifulSoup(r.text, "html.parser")
            for a in soup.find_all("a", href=True):
                href = urljoin(portal_url, a["href"])
                detected = detect_adapter_for_url(href)
                if detected != "civicplus":
                    sub_adapter = get_adapter(detected)
                    if sub_adapter:
                        sub_res = sub_adapter.health_check(href, year)
                        if sub_res.ok:
                            return sub_res
        except Exception:
            pass
    return res


def auto_discover_structured(place_name: str, state_abbr: str, year: int) -> Optional[ProbeResult]:
    slugs = candidate_slugs(place_name, state_abbr)
    probes = [
        ("legistar", lambda s: f"https://{s}.legistar.com/"),
        ("primegov", lambda s: f"https://{s}.primegov.com/public/portal"),
        ("civicclerk", lambda s: f"https://{s}.portal.civicclerk.com/"),
    ]
    for adapter_name, url_fn in probes:
        adapter = get_adapter(adapter_name)
        if not adapter:
            continue
        for slug in slugs:
            res = adapter.health_check(url_fn(slug), year)
            if res.ok and res.item_count > 0:
                return res
    return None


def extract_roster_with_local_llm(roster_url: str, div_id: str, portal_url: str) -> List[Dict[str, str]]:
    if not roster_url:
        return []
    try:
        r = requests.get(roster_url, headers=SETTINGS.headers, timeout=SETTINGS.request_timeout)
        if r.status_code != 200:
            return []
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(r.text, "html.parser")
        for tag in soup(["script", "style", "nav", "footer"]):
            tag.decompose()
        text_chunk = "\n".join(ln.strip() for ln in soup.get_text("\n").splitlines() if ln.strip())[:6000]
        prompt = (
            "Extract current elected councilmembers, mayor, commissioners, or board trustees from the text below.\n"
            "Return ONLY valid JSON as a list of objects with keys: name, role, district, email, phone.\n"
            "Do not invent people not listed in the text.\n\n"
            f"TEXT:\n{text_chunk}"
        )
        llm_resp = requests.post(
            SETTINGS.ollama_url,
            json={"model": SETTINGS.ollama_model, "prompt": prompt, "stream": False, "format": "json"},
            timeout=45,
        )
        if llm_resp.status_code != 200:
            return []
        parsed = json.loads(llm_resp.json().get("response", "[]"))
        if isinstance(parsed, dict):
            parsed = parsed.get("members") or parsed.get("representatives") or []
        members: List[Dict[str, str]] = []
        for item in parsed:
            name = (item.get("name") or "").strip()
            if not name or len(name.split()) < 2:
                continue
            slug = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")
            members.append(
                {
                    "ocd_person_id": f"ocd-person/{slugify_place(div_id)}_{slug}",
                    "name": name,
                    "role": (item.get("role") or "Councilmember").strip(),
                    "district": (item.get("district") or "At-Large").strip(),
                    "email": (item.get("email") or "").strip(),
                    "phone": (item.get("phone") or "").strip(),
                    "website_url": roster_url,
                    "portal_url": portal_url,
                }
            )
        return members
    except Exception:
        return []




_STATE_NAMES = {
    "co": "Colorado", "wy": "Wyoming", "ut": "Utah", "nm": "New Mexico",
    "ks": "Kansas", "ne": "Nebraska", "az": "Arizona", "tx": "Texas",
}


def discover_official_website(place_name: str, state_abbr: str = "CO") -> Optional[str]:
    """Looks up a municipality's official website via Wikidata P856, with municipal domain fallback."""
    clean = _strip_governing_body(place_name) or _to_ascii(place_name).strip()
    st = state_abbr.strip().lower()
    st_full = _STATE_NAMES.get(st, state_abbr.upper())

    # 1. Wikidata entity search -> P856 (official website)
    try:
        sr = requests.get(
            "https://www.wikidata.org/w/api.php",
            params={
                "action": "wbsearchentities",
                "search": f"{clean}, {st_full}",
                "language": "en",
                "limit": 5,
                "format": "json",
            },
            headers={"User-Agent": SETTINGS.user_agent},
            timeout=6,
        )
        if sr.status_code == 200:
            hits = (sr.json() or {}).get("search") or []
            # Prefer hits whose description explicitly mentions the target state
            ordered = sorted(
                hits,
                key=lambda h: 0 if st_full.lower() in (h.get("description") or "").lower() else 1,
            )
            qids = [h["id"] for h in ordered if h.get("id")][:3]
            if qids:
                er = requests.get(
                    "https://www.wikidata.org/w/api.php",
                    params={
                        "action": "wbgetentities",
                        "ids": "|".join(qids),
                        "props": "claims|descriptions",
                        "format": "json",
                    },
                    headers={"User-Agent": SETTINGS.user_agent},
                    timeout=6,
                )
                if er.status_code == 200:
                    entities = (er.json() or {}).get("entities") or {}
                    for qid in qids:
                        ent = entities.get(qid) or {}
                        desc = ((ent.get("descriptions") or {}).get("en") or {}).get("value", "").lower()
                        if st_full.lower() not in desc and len(qids) > 1:
                            continue
                        p856 = (ent.get("claims") or {}).get("P856") or []
                        for claim in p856:
                            val = (((claim.get("mainsnak") or {}).get("datavalue") or {}).get("value") or "").strip()
                            if val.startswith("http://") or val.startswith("https://"):
                                return val
    except Exception:
        pass

    # 2. Lightweight municipal domain probe fallback
    compact = re.sub(r"[^a-z0-9]", "", clean.lower())
    if not compact:
        return None
    candidates = [
        f"https://www.{compact}{st}.gov/",
        f"https://www.{compact}.gov/",
        f"https://www.cityof{compact}.org/",
        f"https://www.{compact}colo.com/" if st == "co" else f"https://www.{compact}{st}.com/",
    ]
    for url in candidates:
        try:
            r = requests.get(url, headers=SETTINGS.headers, timeout=4, allow_redirects=True)
            if r.status_code == 200 and "text/html" in (r.headers.get("content-type") or "").lower():
                return r.url
        except Exception:
            continue
    return None


def discover_portal_and_roster_from_website(
    base_url: str,
    year: int,
) -> Tuple[Optional[ProbeResult], Optional[str]]:
    """Scans an official city website for a vendor portal, agendas/minutes page, and council roster page."""
    try:
        r = requests.get(base_url, headers=SETTINGS.headers, timeout=10, allow_redirects=True)
        if r.status_code != 200:
            return None, None
        final_base = r.url
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(r.text, "html.parser")
    except Exception:
        return None, None

    agenda_candidates: List[Tuple[int, str]] = []
    roster_candidates: List[Tuple[int, str]] = []
    gov_hub: Optional[str] = None

    def _scan_links(page_soup, page_url: str):
        nonlocal gov_hub
        for a in page_soup.find_all("a", href=True):
            raw_href = (a["href"] or "").strip()
            if not raw_href or raw_href.startswith(("#", "mailto:", "tel:", "javascript:")):
                continue
            href = urljoin(page_url, raw_href)
            if not href.startswith(("http://", "https://")):
                continue
            low_href = href.lower()
            low_text = (a.get_text(" ", strip=True) or "").lower()
            combo = f"{low_text} {low_href}"

            # Embedded structured vendor portal wins immediately
            detected = detect_adapter_for_url(href)
            if detected != "civicplus":
                sub = probe_portal(href, year, preferred_adapter=detected)
                if sub.ok:
                    return sub

            if low_href.endswith(".pdf"):
                continue

            if any(k in combo for k in ("agenda", "minutes", "agendacenter", "council_boards", "meetings")):
                score = 0
                if "agenda" in combo:
                    score += 3
                if "minutes" in combo:
                    score += 3
                if "council" in combo:
                    score += 2
                if "agendacenter" in low_href:
                    score += 3
                agenda_candidates.append((score, href))

            if any(k in combo for k in ("city council", "city_council", "city-council", "town council", "elected official", "mayor", "commissioners", "trustees")):
                rscore = 0
                if "city council" in low_text or "city_council" in low_href or "city-council" in low_href:
                    rscore += 5
                if "mayor" in combo or "elected" in combo or "members" in combo:
                    rscore += 2
                if "agenda" in combo or "minutes" in combo:
                    rscore -= 2
                roster_candidates.append((rscore, href))

            if not gov_hub and any(k in low_text for k in ("government", "city government", "your government")):
                gov_hub = href
        return None

    vendor_hit = _scan_links(soup, final_base)
    if vendor_hit:
        roster_candidates.sort(key=lambda x: x[0], reverse=True)
        return vendor_hit, (roster_candidates[0][1] if roster_candidates else None)

    # 1-hop fallback into /government hub if homepage didn't expose agenda/roster links
    if (not agenda_candidates or not roster_candidates) and gov_hub and gov_hub != final_base:
        try:
            gr = requests.get(gov_hub, headers=SETTINGS.headers, timeout=8, allow_redirects=True)
            if gr.status_code == 200:
                from bs4 import BeautifulSoup
                vh2 = _scan_links(BeautifulSoup(gr.text, "html.parser"), gr.url)
                if vh2:
                    roster_candidates.sort(key=lambda x: x[0], reverse=True)
                    return vh2, (roster_candidates[0][1] if roster_candidates else None)
        except Exception:
            pass

    agenda_candidates.sort(key=lambda x: x[0], reverse=True)
    roster_candidates.sort(key=lambda x: x[0], reverse=True)
    best_agenda = agenda_candidates[0][1] if agenda_candidates else final_base
    best_roster = roster_candidates[0][1] if roster_candidates else None

    adapter_type = "gov_web" if get_adapter("gov_web") else "civicplus"
    return (
        ProbeResult(True, "200", 0, "Discovered municipal website/agenda portal", adapter_type, best_agenda),
        best_roster,
    )


def onboard_jurisdiction(
    name: str,
    state: str = "CO",
    level: str = "city",
    portal_url: Optional[str] = None,
    roster_url: Optional[str] = None,
    activate: bool = True,
    db_path: Optional[str] = None,
) -> Dict[str, Any]:
    init_db(db_path)
    year = datetime.now(timezone.utc).year
    div_id = build_ocd_id(name, state, level)
    geo_place = re.sub(
        r"\b(city|town|village|borough|board|council|trustees|of|the|municipality|school|district)\b",
        "",
        name,
        flags=re.I,
    )
    geo_place = re.sub(r"\s+", " ", geo_place).strip() or name
    geo_state = _STATE_NAMES.get(state.strip().lower(), state)
    lat, lng = geocode_jurisdiction(f"{geo_place}, {geo_state}, USA")

    discovered_roster_url = roster_url
    if portal_url:
        probe = probe_portal(portal_url, year)
    else:
        probe = auto_discover_structured(name, state, year)
        if not probe:
            official_site = discover_official_website(name, state)
            if official_site:
                web_probe, found_roster = discover_portal_and_roster_from_website(official_site, year)
                if web_probe:
                    probe = web_probe
                if found_roster and not discovered_roster_url:
                    discovered_roster_url = found_roster
        if not probe:
            probe = ProbeResult(
                False, "N/A", 0, "No structured API auto-matched; queued as unclaimed", "unclaimed", ""
            )

    adapter_obj = get_adapter(probe.adapter_type)
    is_structured_ok = bool(adapter_obj and adapter_obj.is_structured and probe.ok and probe.item_count > 0)
    status = "active" if (activate and is_structured_ok) else "unclaimed"

    conn = get_connection(db_path)
    try:
        existing = conn.execute(
            "SELECT ocd_division_id, status FROM jurisdictions WHERE ocd_division_id = ?",
            (div_id,),
        ).fetchone()
        if existing:
            # Never downgrade an already-active jurisdiction
            final_status = "active" if (existing["status"] or "").lower() == "active" else status
            jcols = {r[1] for r in conn.execute("PRAGMA table_info(jurisdictions)").fetchall()}
            if "roster_url" in jcols:
                conn.execute(
                    """
                    UPDATE jurisdictions
                    SET name = ?, level = ?, lat = COALESCE(?, lat), lng = COALESCE(?, lng),
                        portal_url = COALESCE(NULLIF(?, ''), portal_url),
                        roster_url = COALESCE(NULLIF(?, ''), roster_url),
                        adapter_type = ?, status = ?
                    WHERE ocd_division_id = ?
                    """,
                    (name, level, lat, lng, probe.normalized_portal_url, discovered_roster_url or "", probe.adapter_type, final_status, div_id),
                )
            else:
                conn.execute(
                    """
                    UPDATE jurisdictions
                    SET name = ?, level = ?, lat = COALESCE(?, lat), lng = COALESCE(?, lng),
                        portal_url = COALESCE(NULLIF(?, ''), portal_url),
                        adapter_type = ?, status = ?
                    WHERE ocd_division_id = ?
                    """,
                    (name, level, lat, lng, probe.normalized_portal_url, probe.adapter_type, final_status, div_id),
                )
            status = final_status
        else:
            jcols = {r[1] for r in conn.execute("PRAGMA table_info(jurisdictions)").fetchall()}
            if "roster_url" in jcols:
                conn.execute(
                    """
                    INSERT INTO jurisdictions
                    (ocd_division_id, name, level, lat, lng, portal_url, roster_url, adapter_type, poll_tier, status)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'standard', ?)
                    """,
                    (div_id, name, level, lat or 0.0, lng or 0.0, probe.normalized_portal_url, discovered_roster_url or "", probe.adapter_type, status),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO jurisdictions
                    (ocd_division_id, name, level, lat, lng, portal_url, adapter_type, poll_tier, status)
                    VALUES (?, ?, ?, ?, ?, ?, ?, 'standard', ?)
                    """,
                    (div_id, name, level, lat or 0.0, lng or 0.0, probe.normalized_portal_url, probe.adapter_type, status),
                )

        roster_added = 0
        if discovered_roster_url:
            for m in extract_roster_with_local_llm(discovered_roster_url, div_id, probe.normalized_portal_url):
                cur = conn.execute(
                    """
                    INSERT OR IGNORE INTO entities
                    (ocd_person_id, jurisdiction_id, name, entity_type, role, district, website_url, portal_url, email, phone, active)
                    VALUES (?, ?, ?, 'legislator', ?, ?, ?, ?, ?, ?, 1)
                    """,
                    (
                        m["ocd_person_id"],
                        div_id,
                        m["name"],
                        m["role"],
                        m["district"],
                        m["website_url"],
                        m["portal_url"],
                        m["email"],
                        m["phone"],
                    ),
                )
                if cur.rowcount > 0:
                    roster_added += 1

        conn.commit()
        return {
            "ocd_division_id": div_id,
            "name": name,
            "adapter_type": probe.adapter_type,
            "status": status,
            "portal_url": probe.normalized_portal_url,
            "roster_url": discovered_roster_url or "",
            "roster_added": roster_added,
        }
    finally:
        conn.close()


def build_onboarding_first_look(
    onboard_result: Dict[str, Any],
    *,
    state: str = "CO",
    level: str = "city",
    db_path: Optional[str] = None,
    proposals_dir: Optional[Path] = None,
    probe_documents: bool = True,
) -> Dict[str, Any]:
    """Runs a deterministic first-look diagnostic for a newly scouted jurisdiction
    and writes an actionable operator handoff brief to proposals/onboarding/<slug>.json.
    """
    div_id = onboard_result.get("ocd_division_id") or build_ocd_id(
        onboard_result.get("name") or "unknown", state, level
    )
    name = onboard_result.get("name") or div_id.split(":")[-1].replace("_", " ").title()
    adapter_type = (onboard_result.get("adapter_type") or "unclaimed").strip().lower()
    portal_url = (onboard_result.get("portal_url") or "").strip()
    roster_url = (onboard_result.get("roster_url") or "").strip()
    year = datetime.now(timezone.utc).year

    active_entities = 0
    if db_path:
        try:
            conn = get_connection(db_path)
            try:
                row = conn.execute(
                    "SELECT COUNT(*) FROM entities WHERE jurisdiction_id = ? AND active = 1",
                    (div_id,),
                ).fetchone()
                active_entities = int(row[0] or 0) if row else 0
            finally:
                conn.close()
        except Exception:
            active_entities = 0

    minutes_count = 0
    agenda_count = 0
    sample_doc_title = ""
    fetch_error = ""
    adapter_obj = get_adapter(adapter_type) if adapter_type and adapter_type != "unclaimed" else None
    is_structured = bool(adapter_obj and getattr(adapter_obj, "is_structured", False))

    if probe_documents and adapter_obj and portal_url:
        try:
            docs = adapter_obj.fetch_documents(div_id, portal_url, year=year, limit=15)
            for d in docs:
                dt = (getattr(d, "doc_type", "") or "").lower()
                if dt == "minutes":
                    minutes_count += 1
                else:
                    agenda_count += 1
            if docs:
                sample_doc_title = (getattr(docs[0], "title", "") or "")[:120]
        except Exception as exc:
            fetch_error = str(exc)[:220]

    blockers: List[str] = []
    operator_actions: List[str] = []
    suggested_commands: List[str] = []

    if not portal_url or adapter_type in ("", "unclaimed"):
        blockers.append("no_portal_found")
        operator_actions.append(
            f"Find the official meeting minutes/agendas portal URL for {name} (CivicClerk, PrimeGov, Legistar, eSCRIBE, or municipal meetings page)."
        )
        suggested_commands.append(
            f'.\\.venv\\Scripts\\python.exe -m civicpulse.cli onboard --name "{name}" --state {state.upper()} --level {level} --portal-url "<PORTAL_URL>" --run-pipeline'
        )
    elif fetch_error:
        blockers.append("portal_fetch_error")
        operator_actions.append(
            f"Portal {portal_url} ({adapter_type}) returned an error during first-look probe: {fetch_error}. Verify URL or check if a different vendor portal is linked."
        )
        suggested_commands.append(
            f'.\\.venv\\Scripts\\python.exe -m civicpulse.cli onboard --name "{name}" --state {state.upper()} --level {level} --portal-url "<VERIFIED_PORTAL_URL>" --run-pipeline'
        )
    elif agenda_count > 0 and minutes_count == 0:
        blockers.append("agendas_only_no_minutes")
        operator_actions.append(
            f"Portal ({adapter_type}) lists {agenda_count} agenda/packet doc(s) but 0 separate Minutes files. "
            f"Locate the separate Minutes archive URL for {name} so roll-call votes can be extracted."
        )
        suggested_commands.append(
            f'.\\.venv\\Scripts\\python.exe -m civicpulse.cli onboard --name "{name}" --state {state.upper()} --level {level} --portal-url "<MINUTES_ARCHIVE_URL>" --run-pipeline'
        )
    elif not is_structured and minutes_count == 0:
        blockers.append("static_landing_page_no_minutes")
        operator_actions.append(
            f"Discovered {portal_url} via {adapter_type}, but 0 minutes PDFs were found on the page. "
            f"Check if {name} hosts meetings on an external vendor portal (Granicus, CivicClerk, PrimeGov, eSCRIBE, or Legistar)."
        )
        suggested_commands.append(
            f'.\\.venv\\Scripts\\python.exe -m civicpulse.cli onboard --name "{name}" --state {state.upper()} --level {level} --portal-url "<EXTERNAL_PORTAL_URL>" --run-pipeline'
        )

    if active_entities == 0 and not roster_url and minutes_count == 0:
        blockers.append("missing_roster_source")
        operator_actions.append(
            f"No active officials or council roster webpage detected yet for {name}. "
            f"Supply the official Mayor/Council webpage URL so roll-call votes can match."
        )
        suggested_commands.append(
            f'.\\.venv\\Scripts\\python.exe -m civicpulse.cli sync-rosters --jurisdiction "{div_id}" --roster-url "<ROSTER_URL>" --force'
        )

    if not blockers:
        readiness = "ready_to_activate"
        operator_actions.append(
            f"Ready for automated ingestion ({adapter_type}, {minutes_count} minutes / {agenda_count} agendas found). "
            f"Run initial watch + work or let the daily runner pick it up."
        )
        suggested_commands.append(
            f'.\\.venv\\Scripts\\python.exe -m civicpulse.cli watch --jurisdiction "{div_id}" --force ; '
            f'.\\.venv\\Scripts\\python.exe -m civicpulse.cli work --jurisdiction "{div_id}" --doc-type minutes --limit 5'
        )
    else:
        readiness = "needs_operator_action"

    brief: Dict[str, Any] = {
        "kind": "onboarding_first_look",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "jurisdiction_id": div_id,
        "name": name,
        "state": state.upper(),
        "level": level,
        "readiness": readiness,
        "blockers": blockers,
        "findings": {
            "portal_url": portal_url,
            "detected_adapter": adapter_type,
            "is_structured": is_structured,
            "minutes_count": minutes_count,
            "agenda_count": agenda_count,
            "sample_doc_title": sample_doc_title,
            "roster_url": roster_url,
            "active_entities": active_entities,
            "fetch_error": fetch_error,
        },
        "operator_actions": operator_actions,
        "suggested_commands": list(dict.fromkeys(suggested_commands)),
    }

    target_dir = Path(proposals_dir) if proposals_dir is not None else Path("proposals") / "onboarding"
    try:
        target_dir.mkdir(parents=True, exist_ok=True)
        slug = re.sub(r"[^a-z0-9]+", "_", div_id.split(":")[-1].lower()).strip("_") or "jurisdiction"
        out_path = target_dir / f"{slug}.json"
        out_path.write_text(json.dumps(brief, indent=2, ensure_ascii=False), encoding="utf-8")
        brief["brief_path"] = str(out_path)
    except Exception:
        brief["brief_path"] = ""

    return brief
