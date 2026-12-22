from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import requests
from bs4 import BeautifulSoup
from pydantic import BaseModel, Field

from civicpulse.agents.local_runner import LLMCallable, RunnerConfig, run_structured_agent
from civicpulse.pipeline.validators import clean_district, sanitize_contact_field, validate_roster_batch

HEADERS = {"User-Agent": "CivicPulse/2.0 (https://civics-d03.pages.dev)"}


class ExtractedRosterMember(BaseModel):
    name: str = Field(..., min_length=2)
    role: str = "Councilmember"
    district: str = "At-Large"
    email: str = ""
    phone: str = ""
    website_url: str = ""
    verbatim_quote: str = ""


class RosterExtractionBatch(BaseModel):
    members: List[ExtractedRosterMember] = Field(default_factory=list)


@dataclass
class RosterDiffResult:
    status: str  # "ok" | "dry_run" | "needs_review" | "empty_source"
    jurisdiction_id: str
    extracted_count: int = 0
    added: List[str] = field(default_factory=list)
    updated: List[str] = field(default_factory=list)
    deactivated: List[str] = field(default_factory=list)
    rejected: List[Dict[str, Any]] = field(default_factory=list)
    model_used: str = ""
    error: str = ""


def _norm_name(name: str) -> str:
    cleaned = re.sub(
        r"^(?:mayor|councilmember|councillor|council\s+member|commissioner|director|president|vice\s+mayor)\s+",
        "",
        (name or "").strip(),
        flags=re.I,
    )
    return re.sub(r"\s+", " ", cleaned).strip().lower()


def _slugify_person_id(jurisdiction_id: str, name: str) -> str:
    jur_slug = jurisdiction_id.split(":")[-1].strip().lower()
    person_slug = re.sub(r"[^a-z0-9]+", "-", _norm_name(name)).strip("-")
    return f"ocd-person/{jur_slug}-{person_slug}"


def html_to_roster_text(raw_html_or_text: str, max_chars: int = 5000) -> str:
    txt = raw_html_or_text or ""
    if "<html" in txt.lower() or "<body" in txt.lower() or "<table" in txt.lower() or "<div" in txt.lower():
        soup = BeautifulSoup(txt, "html.parser")
        for bad in soup(["script", "style", "noscript", "svg", "nav", "footer", "header"]):
            bad.decompose()
        txt = "\n".join(" ".join(ln.split()) for ln in soup.get_text("\n").splitlines() if ln.strip())
    return re.sub(r"\n{3,}", "\n\n", txt).strip()[:max_chars]


def fetch_roster_page_text(url: str, timeout: int = 20) -> str:
    r = requests.get(url, headers=HEADERS, timeout=timeout, allow_redirects=True)
    r.raise_for_status()
    return html_to_roster_text(r.text)


def compute_roster_diff(
    existing_entities: Sequence[Dict[str, Any]],
    proposed_members: Sequence[Dict[str, Any]],
    *,
    deactivate_missing: bool = False,
    min_active_guard: int = 3,
) -> Dict[str, List[Dict[str, Any]]]:
    """Computes election-safe additions, updates, and optional deactivations."""
    by_norm: Dict[str, Dict[str, Any]] = {}
    for ent in existing_entities:
        key = _norm_name(str(ent.get("name") or ""))
        if key:
            by_norm[key] = dict(ent)

    seen_proposed: set[str] = set()
    to_add: List[Dict[str, Any]] = []
    to_update: List[Dict[str, Any]] = []

    for m in proposed_members:
        key = _norm_name(str(m.get("name") or ""))
        if not key or key in seen_proposed:
            continue
        seen_proposed.add(key)

        if key in by_norm:
            cur = by_norm[key]
            merged = dict(cur)
            merged["active"] = 1
            for fld in ("role", "district", "email", "phone", "website_url"):
                raw_val = (m.get(fld) or "").strip()
                if fld == "district" and raw_val:
                    val = clean_district(raw_val)
                elif fld in ("email", "phone"):
                    val = sanitize_contact_field(raw_val, kind=fld)
                else:
                    val = raw_val
                if val:
                    merged[fld] = val
            to_update.append(merged)
        else:
            to_add.append({
                "name": str(m.get("name") or "").strip(),
                "role": (m.get("role") or "Councilmember").strip(),
                "district": clean_district(m.get("district")),
                "email": sanitize_contact_field(m.get("email"), kind="email"),
                "phone": sanitize_contact_field(m.get("phone"), kind="phone"),
                "website_url": (m.get("website_url") or "").strip(),
                "active": 1,
            })

    to_deactivate: List[Dict[str, Any]] = []
    if deactivate_missing and len(seen_proposed) >= min_active_guard:
        for key, cur in by_norm.items():
            if cur.get("active", 1) in (1, True) and key not in seen_proposed:
                deact = dict(cur)
                deact["active"] = 0
                to_deactivate.append(deact)

    return {"add": to_add, "update": to_update, "deactivate": to_deactivate}


def _apply_diff_to_db(
    db_path: Path | str,
    jurisdiction_id: str,
    diff: Dict[str, List[Dict[str, Any]]],
) -> None:
    conn = sqlite3.connect(str(db_path))
    try:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(entities)").fetchall()}
        for item in diff["add"]:
            pid = _slugify_person_id(jurisdiction_id, item["name"])
            if {"ocd_person_id", "jurisdiction_id", "name", "active"}.issubset(cols):
                conn.execute(
                    """
                    INSERT OR IGNORE INTO entities
                        (ocd_person_id, jurisdiction_id, name, role, district, email, phone, website_url, active)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1)
                    """,
                    (
                        pid,
                        jurisdiction_id,
                        item["name"],
                        item["role"],
                        item["district"],
                        item["email"],
                        item["phone"],
                        item["website_url"],
                    ),
                )
        for item in diff["update"]:
            if item.get("ocd_person_id"):
                conn.execute(
                    """
                    UPDATE entities
                    SET role = COALESCE(NULLIF(?, ''), role),
                        district = COALESCE(NULLIF(?, ''), district),
                        email = COALESCE(NULLIF(?, ''), email),
                        phone = COALESCE(NULLIF(?, ''), phone),
                        website_url = COALESCE(NULLIF(?, ''), website_url),
                        active = 1
                    WHERE ocd_person_id = ?
                    """,
                    (
                        item.get("role", ""),
                        item.get("district", ""),
                        item.get("email", ""),
                        item.get("phone", ""),
                        item.get("website_url", ""),
                        item["ocd_person_id"],
                    ),
                )
        for item in diff["deactivate"]:
            if item.get("ocd_person_id"):
                conn.execute(
                    "UPDATE entities SET active = 0 WHERE ocd_person_id = ?",
                    (item["ocd_person_id"],),
                )
        conn.commit()
    finally:
        conn.close()


def run_roster_agent(
    *,
    jurisdiction_id: str,
    jurisdiction_name: str,
    existing_entities: Sequence[Dict[str, Any]],
    source_text: str = "",
    roster_url: str = "",
    deactivate_missing: bool = False,
    dry_run: bool = True,
    db_path: Optional[Path | str] = None,
    config: Optional[RunnerConfig] = None,
    llm_fn: Optional[LLMCallable] = None,
    page_fetch_fn: Callable[[str], str] = fetch_roster_page_text,
) -> RosterDiffResult:
    text = html_to_roster_text(source_text)
    if not text and roster_url:
        try:
            text = page_fetch_fn(roster_url)
        except Exception as exc:
            return RosterDiffResult(
                status="needs_review",
                jurisdiction_id=jurisdiction_id,
                error=f"Failed to fetch roster_url {roster_url}: {exc}",
            )

    if len(text) < 40:
        return RosterDiffResult(
            status="empty_source",
            jurisdiction_id=jurisdiction_id,
            error="Insufficient roster source text (<40 chars)",
        )

    prompt = (
        "You are a civic records extractor extracting currently seated elected officials.\n"
        "Rules:\n"
        "1. Extract ONLY currently seated elected officials explicitly named in TEXT. Never invent placeholder or synthetic names.\n"
        "2. EXCLUDE non-elected staff, clerks, city/town/county managers, attorneys, superintendents, specialists, monitors, or municipal departments.\n"
        "3. Leave email or phone as \"\" (empty string) if not explicitly shown — NEVER write 'Not provided', 'N/A', or 'None'.\n"
        "4. Put only geographic wards/districts or 'At-Large' in district — NEVER put phone numbers or '(virtual)' in district.\n"
        "5. At most ONE official may hold role 'Mayor' (use 'Mayor Pro Tem' or 'Councilmember' for others).\n"
        "Return ONLY valid JSON matching key 'members' (list of objects with keys: "
        "name, role, district, email, phone). Keep JSON compact and omit empty optional fields.\n\n"
        f"JURISDICTION: {jurisdiction_name} ({jurisdiction_id})\n"
        f"TEXT:\n{text}"
    )
    cfg = config or RunnerConfig.from_env()
    res = run_structured_agent(
        prompt,
        RosterExtractionBatch,
        config=cfg,
        max_retries=2,
        require_evidence=False,
        llm_fn=llm_fn,
    )
    if not res.ok or res.data is None:
        return RosterDiffResult(
            status="needs_review",
            jurisdiction_id=jurisdiction_id,
            model_used=res.model,
            error="; ".join(res.errors[-2:]),
        )

    raw_members = [m.model_dump() for m in res.data.members]
    vrep = validate_roster_batch(raw_members, source_text=text, min_seats=1, max_seats=25)
    if vrep.needs_review:
        return RosterDiffResult(
            status="needs_review",
            jurisdiction_id=jurisdiction_id,
            extracted_count=len(raw_members),
            rejected=vrep.rejected,
            model_used=res.model,
            error="; ".join(vrep.review_reasons),
        )

    diff = compute_roster_diff(
        existing_entities,
        vrep.accepted,
        deactivate_missing=deactivate_missing,
    )
    if not dry_run and db_path is not None:
        _apply_diff_to_db(db_path, jurisdiction_id, diff)

    return RosterDiffResult(
        status="dry_run" if dry_run else "ok",
        jurisdiction_id=jurisdiction_id,
        extracted_count=len(vrep.accepted),
        added=[x["name"] for x in diff["add"]],
        updated=[x["name"] for x in diff["update"]],
        deactivated=[x["name"] for x in diff["deactivate"]],
        rejected=vrep.rejected,
        model_used=res.model,
    )


def make_roster_job_handler(
    *,
    db_path: Optional[Path | str] = None,
    dry_run: bool = False,
    config: Optional[RunnerConfig] = None,
    llm_fn: Optional[LLMCallable] = None,
    page_fetch_fn: Callable[[str], str] = fetch_roster_page_text,
):
    def _handler(job: Dict[str, Any]) -> Tuple[bool, Dict[str, Any], str]:
        payload = json.loads(job.get("payload_json") or "{}")
        r_url = payload.get("roster_url") or ""
        if not r_url and db_path:
            try:
                _c = sqlite3.connect(str(db_path))
                _row = _c.execute(
                    "SELECT roster_url FROM jurisdictions WHERE ocd_division_id = ?",
                    (job["jurisdiction_id"],),
                ).fetchone()
                _c.close()
                if _row and _row[0]:
                    r_url = str(_row[0]).strip()
            except Exception:
                pass
        r = run_roster_agent(
            jurisdiction_id=job["jurisdiction_id"],
            jurisdiction_name=payload.get("jurisdiction_name") or job["jurisdiction_id"],
            existing_entities=payload.get("existing_entities") or [],
            source_text=payload.get("source_text") or "",
            roster_url=r_url,
            deactivate_missing=bool(payload.get("deactivate_missing", False)),
            dry_run=dry_run,
            db_path=db_path,
            config=config,
            llm_fn=llm_fn,
            page_fetch_fn=page_fetch_fn,
        )
        ok = r.status in ("ok", "dry_run")
        return ok, r.__dict__, r.model_used

    return _handler
