"""Scaled Before-the-Vote Agenda Preview Generator (civicpulse/pipeline/scale_agenda_previews.py).

Scans upcoming and recent `agenda` documents across ALL active jurisdictions in
`core_civic.db`, extracts top 3-4 substantive policy items deterministically with
optional Ollama plain-English enrichment (`--use-ollama`), and writes
`public/data/agenda_previews.json`.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sqlite3
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import requests

from civicpulse.agents.flash_fallback import call_gemini_flash, is_flash_available

OLLAMA_URL = os.getenv("OLLAMA_URL", "http://127.0.0.1:11434/api/generate")
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "qwen2.5:3b")

DOLLAR_RE = re.compile(r"\$[0-9][0-9,]*(?:\.[0-9]+)?(?:\s*(?:million|billion|thousand|m|k))?", re.IGNORECASE)
MEASURE_NUM_RE = re.compile(
    r"\b(?:ordinance|resolution|bill)\s+(?:no\.?\s*)?([A-Z0-9][A-Z0-9\-\.]{1,16})",
    re.IGNORECASE,
)
META_AI_RE = re.compile(r"^(?:here is|sure,|as an ai|this summary|in summary)", re.IGNORECASE)

SUBSTANTIVE_HINTS = re.compile(
    r"\b(ordinance|resolution|zoning|rezon|budget|tax|fee|utility|housing|development|"
    r"annexation|contract|agreement|appropriation|capital|transit|water|park|amendment|public\s+hearing)\b",
    re.IGNORECASE,
)
SKIP_LINE_RE = re.compile(
    r"^\s*(call to order|roll call|pledge|adjourn|approval of minutes|executive session|"
    r"page\s+\d+|council\s+member|mayor|city\s+clerk|public\s+comment|announcements)\b",
    re.IGNORECASE,
)


def extract_substantive_items_from_text(raw_text: str, max_items: int = 4) -> List[Dict[str, str]]:
    if not raw_text:
        return []
    lines = [re.sub(r"\s+", " ", ln).strip() for ln in raw_text.splitlines()]
    items: List[Dict[str, str]] = []
    seen = set()

    for ln in lines:
        if len(ln) < 28 or len(ln) > 260:
            continue
        if SKIP_LINE_RE.search(ln):
            continue
        if not SUBSTANTIVE_HINTS.search(ln):
            continue
        clean = re.sub(r"^\s*(?:[0-9]+[A-Za-z]?\.|[A-Z]\.|Item\s+[0-9A-Za-z.-]+:?)\s*", "", ln).strip(" -:")
        key = re.sub(r"[^a-z0-9]+", " ", clean.lower()).strip()[:48]
        if len(clean) < 22 or key in seen:
            continue
        seen.add(key)
        items.append({"title": clean[:180], "plain_summary": ""})
        if len(items) >= max_items:
            break
    return items


def evaluate_agenda_summary(summary: str, source_text: str) -> Tuple[bool, str]:
    """Deterministic evaluator: verifies length, neutral style, and verbatim citation of numbers/dollars."""
    s = re.sub(r"\s+", " ", (summary or "")).strip().strip('"')
    if len(s) < 20 or len(s) > 260:
        return False, f"invalid_length:{len(s)}"
    if META_AI_RE.search(s):
        return False, "meta_ai_phrasing"

    src_low = (source_text or "").lower()
    src_compact = re.sub(r"[\s,]+", "", src_low)

    for m in DOLLAR_RE.finditer(s):
        raw_amt = m.group(0).lower()
        amt_compact = re.sub(r"[\s,]+", "", raw_amt)
        if raw_amt not in src_low and amt_compact not in src_compact:
            return False, f"ungrounded_dollar:{m.group(0)}"

    for m in MEASURE_NUM_RE.finditer(s):
        code = m.group(1).lower().strip(".")
        if len(code) >= 2 and code not in src_low:
            return False, f"ungrounded_measure_number:{m.group(1)}"

    return True, "ok"


def polish_item_summary_ollama(jur_name: str, item_title: str, context_text: str = "") -> str:
    ctx = f"\nEXCERPT:\n{context_text[:1200]}" if context_text else ""
    prompt = (
        f"In 1 short neutral plain-English sentence (under 30 words), explain what this upcoming "
        f"{jur_name} agenda item means for residents. Use ONLY facts in the text; do NOT invent dollar amounts or numbers.\n"
        f"ITEM: {item_title}{ctx}"
    )
    try:
        r = requests.post(
            OLLAMA_URL,
            json={
                "model": OLLAMA_MODEL,
                "prompt": prompt,
                "stream": False,
                "options": {"temperature": 0.1, "num_predict": 70},
            },
            timeout=25,
        )
        if r.status_code == 200:
            return re.sub(r"\s+", " ", (r.json().get("response") or "")).strip().strip('"')
    except Exception:
        pass
    return ""


def summarize_agenda_item_gated(
    jur_name: str,
    item_title: str,
    source_text: str,
    *,
    local_fn: Optional[Callable[[str, str, str], str]] = None,
    flash_fn: Optional[Callable[[str], Optional[str]]] = None,
    enable_flash_fallback: bool = True,
) -> Tuple[str, str]:
    """Escalation ladder: Local Ollama -> Deterministic Citation Evaluator -> Gemini Flash free tier."""
    grounding_blob = f"{item_title}\n{source_text}"
    run_local = local_fn or polish_item_summary_ollama

    # Tier 1: Local Ollama -> Evaluate
    local_txt = run_local(jur_name, item_title, source_text)
    ok, _reason = evaluate_agenda_summary(local_txt, grounding_blob)
    if ok:
        return local_txt, "ollama"

    # Tier 2: Escalate to Gemini Flash free tier if configured
    can_flash = bool(enable_flash_fallback) and (flash_fn is not None or is_flash_available())
    if can_flash:
        prompt = (
            f"In 1 neutral plain-English sentence (under 30 words), explain what this upcoming "
            f"{jur_name} agenda item means for local residents. Use ONLY facts present below; "
            f"never invent dollar figures or ordinance numbers.\n"
            f"ITEM: {item_title}\nEXCERPT:\n{source_text[:1500]}"
        )
        call_flash = flash_fn or (lambda p: call_gemini_flash(p, json_mode=False))
        try:
            flash_txt = re.sub(r"\s+", " ", (call_flash(prompt) or "")).strip().strip('"')
            ok_f, _reason_f = evaluate_agenda_summary(flash_txt, grounding_blob)
            if ok_f:
                return flash_txt, "gemini_flash"
        except Exception:
            pass

    return "", "rejected"


def generate_scaled_agenda_previews(
    db_path: Path = Path("core_civic.db"),
    out_path: Path = Path("public/data/agenda_previews.json"),
    days_back: int = 7,
    days_ahead: int = 45,
    use_ollama: bool = False,
    fetch_missing: bool = False,
    max_fetch: int = 15,
    enable_flash_fallback: bool = True,
) -> Dict[str, Any]:
    conn = sqlite3.connect(db_path, timeout=15.0)
    conn.row_factory = sqlite3.Row

    today = dt.date.today()
    start_iso = (today - dt.timedelta(days=days_back)).isoformat()
    end_iso = (today + dt.timedelta(days=days_ahead)).isoformat()

    rows = conn.execute(
        """
        SELECT d.doc_id, d.jurisdiction_id, j.name AS jurisdiction_name,
               d.meeting_date, d.title, d.source_url, d.raw_text, j.portal_url
        FROM documents d
        JOIN jurisdictions j ON j.ocd_division_id = d.jurisdiction_id
        WHERE j.status = 'active'
          AND LOWER(d.doc_type) = 'agenda'
          AND d.meeting_date IS NOT NULL
          AND d.meeting_date >= ?
          AND d.meeting_date <= ?
        ORDER BY d.meeting_date ASC, d.doc_id DESC
        """,
        (start_iso, end_iso),
    ).fetchall()

    fetched_agendas = 0
    summaries_local = 0
    summaries_flash = 0
    summaries_rejected = 0

    previews: List[Dict[str, Any]] = []
    seen_meetings = set()
    jurs_covered = set()

    try:
        for r in rows:
            mkey = (r["jurisdiction_id"], str(r["meeting_date"])[:10], (r["title"] or "")[:40].lower())
            if mkey in seen_meetings:
                continue
            seen_meetings.add(mkey)

            raw_text = r["raw_text"] or ""
            if fetch_missing and len(raw_text.strip()) < 120 and r["source_url"] and fetched_agendas < max_fetch:
                try:
                    from civicpulse.pipeline.worker import fetch_document_text

                    dl_text = fetch_document_text(str(r["source_url"]), doc_type="agenda")
                    if dl_text and len(dl_text.strip()) >= 120:
                        raw_text = dl_text
                        with conn:
                            conn.execute("UPDATE documents SET raw_text = ? WHERE doc_id = ?", (raw_text, r["doc_id"]))
                        fetched_agendas += 1
                except Exception:
                    pass

            items = extract_substantive_items_from_text(raw_text, max_items=4)
            if use_ollama and items:
                for it in items[:3]:
                    summary, src = summarize_agenda_item_gated(
                        r["jurisdiction_name"],
                        it["title"],
                        raw_text,
                        enable_flash_fallback=enable_flash_fallback,
                    )
                    it["plain_summary"] = summary
                    if src == "ollama":
                        summaries_local += 1
                    elif src == "gemini_flash":
                        summaries_flash += 1
                    else:
                        summaries_rejected += 1

            previews.append(
                {
                    "doc_id": r["doc_id"],
                    "jurisdiction_id": r["jurisdiction_id"],
                    "jurisdiction_name": r["jurisdiction_name"],
                    "meeting_date": str(r["meeting_date"])[:10],
                    "meeting_title": r["title"] or "Scheduled Council / Board Meeting",
                    "source_url": r["source_url"] or r["portal_url"] or "",
                    "items": items,
                    "has_extracted_items": len(items) > 0,
                }
            )
            jurs_covered.add(r["jurisdiction_id"])
    finally:
        conn.close()

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(previews, indent=2) + "\n", encoding="utf-8")
    return {
        "previews_written": len(previews),
        "with_substantive_items": sum(1 for p in previews if p["has_extracted_items"]),
        "jurisdictions_covered": len(jurs_covered),
        "fetched_agendas": fetched_agendas,
        "summaries_local": summaries_local,
        "summaries_flash": summaries_flash,
        "summaries_rejected": summaries_rejected,
        "path": str(out_path),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Scale Before-the-Vote agenda previews across all active jurisdictions")
    parser.add_argument("--db", default="core_civic.db")
    parser.add_argument("--out", default="public/data/agenda_previews.json")
    parser.add_argument("--use-ollama", action="store_true")
    parser.add_argument("--fetch-missing", action="store_true", help="Download missing raw_text for upcoming agendas")
    parser.add_argument("--max-fetch", type=int, default=15)
    args = parser.parse_args()
    res = generate_scaled_agenda_previews(
        Path(args.db),
        Path(args.out),
        use_ollama=args.use_ollama,
        fetch_missing=args.fetch_missing,
        max_fetch=args.max_fetch,
    )
    print("[AGENDA-PREVIEWS-SCALED]", json.dumps(res))


if __name__ == "__main__":
    main()
