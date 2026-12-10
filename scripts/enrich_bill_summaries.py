"""
Targeted Bill Summary, Impact & Comment Enricher.
- Deterministically labels multi-amendment budget blocks & backfills missing roll-call rows.
- Uses local Ollama (qwen2.5:3b, num_ctx=4096) on budget/amendment & high-impact events to
  populate events.summary_details_json (topics, potential impacts, fiscal scope, key comments).
"""
import argparse
import json
import os
import re
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
import requests

OLLAMA_URL = os.getenv("OLLAMA_URL", "http://127.0.0.1:11434/api/generate")
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "qwen2.5:3b")

BOILERPLATE_RE = re.compile(
    r"^(voted\s+(in\s+favor\s+of|against|yes|no)\s+the\s+(amendment|motion|bill|item|measure)\.?)$",
    re.I,
)

AMENDMENT_BLOCK_RE = re.compile(
    r"(?P<file_id>\d{2}-\d{4})\s+(?P<heading>[^\n]+?Amendment\s+#?\d+[^\n]*?(?:\n[^\n]{0,40}Budget)?)"
    r".*?Aye:\s*(?P<ayes>.*?)\((?P<yes_cnt>\d+)\)\s*Nay:\s*(?P<nays>.*?)\((?P<no_cnt>\d+)\)",
    re.DOTALL | re.IGNORECASE,
)


def _clean_text(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "")).strip()


def _parse_name_list(raw_names: str) -> List[str]:
    txt = re.sub(r"\bPage\s+\d+\b", " ", raw_names or "", flags=re.I)
    txt = _clean_text(txt)
    if not txt or re.match(r"^\(?none\)?$", txt, re.I):
        return []
    return [p.strip(" .;") for p in txt.split(",") if p.strip(" .;")]


def _match_surname_to_entity(surname: str, entities: List[Dict[str, str]]) -> Optional[str]:
    s_low = surname.lower().strip()
    if not s_low:
        return None
    for ent in entities:
        name_low = (ent["name"] or "").lower()
        if name_low.endswith(s_low) or s_low in name_low.split():
            return ent["ocd_person_id"]
    for ent in entities:
        if s_low in (ent["name"] or "").lower():
            return ent["ocd_person_id"]
    return None


def repair_multi_amendment_rollcalls(conn: sqlite3.Connection) -> int:
    """Labels numbered budget amendments and backfills missing Aye/Nay rows from documents.raw_text."""
    rows = conn.execute(
        """
        SELECT DISTINCT e.doc_id, e.jurisdiction_id, d.raw_text
        FROM events e
        JOIN documents d ON d.doc_id = e.doc_id
        WHERE e.title LIKE '%Budget Amendment%'
          AND LENGTH(COALESCE(d.raw_text, '')) > 500
        """
    ).fetchall()

    repaired_events = 0
    for doc_id, jur_id, raw_text in rows:
        blocks = []
        for m in AMENDMENT_BLOCK_RE.finditer(raw_text):
            heading = _clean_text(m.group("heading"))
            blocks.append(
                {
                    "file_id": m.group("file_id").strip(),
                    "heading": heading,
                    "yes_cnt": int(m.group("yes_cnt")),
                    "no_cnt": int(m.group("no_cnt")),
                    "ayes": _parse_name_list(m.group("ayes")),
                    "nays": _parse_name_list(m.group("nays")),
                }
            )
        if not blocks:
            continue

        entities = [
            dict(r)
            for r in conn.execute(
                "SELECT ocd_person_id, name FROM entities WHERE jurisdiction_id = ? AND COALESCE(active, 1) = 1",
                (jur_id,),
            ).fetchall()
        ]
        ev_rows = conn.execute(
            """
            SELECT event_id, title, outcome, yes_count, no_count, summary_details_json
            FROM events
            WHERE doc_id = ? AND title LIKE '%Budget Amendment%'
            ORDER BY event_id
            """,
            (doc_id,),
        ).fetchall()

        used_files = set()
        for ev in ev_rows:
            ev_id = ev["event_id"]
            existing_votes = {
                r["entity_id"]: (r["value"] or "").lower()
                for r in conn.execute(
                    "SELECT entity_id, value FROM entity_actions WHERE event_id = ? AND action_type = 'vote'",
                    (ev_id,),
                ).fetchall()
            }

            best_block = None
            best_score = -1
            for b in blocks:
                if b["file_id"] in used_files:
                    continue
                if b["yes_cnt"] != (ev["yes_count"] or 0) or b["no_cnt"] != (ev["no_count"] or 0):
                    continue
                overlap = 0
                for nm in b["ayes"]:
                    eid = _match_surname_to_entity(nm, entities)
                    if eid and existing_votes.get(eid) in ("yes", "aye", "yea"):
                        overlap += 2
                for nm in b["nays"]:
                    eid = _match_surname_to_entity(nm, entities)
                    if eid and existing_votes.get(eid) in ("no", "nay"):
                        overlap += 2
                if overlap > best_score:
                    best_score = overlap
                    best_block = b

            if not best_block:
                continue

            used_files.add(best_block["file_id"])
            stage_label = f"{best_block['file_id']} \u2014 {best_block['heading']}"

            # Backfill missing Aye/Nay rows strictly from official roll-call list
            for val, name_list in (("Yes", best_block["ayes"]), ("No", best_block["nays"])):
                for nm in name_list:
                    eid = _match_surname_to_entity(nm, entities)
                    if eid and eid not in existing_votes:
                        conn.execute(
                            """
                            INSERT INTO entity_actions (event_id, entity_id, action_type, value, rationale_summary, verbatim_quote)
                            VALUES (?, ?, 'vote', ?, '', '')
                            """,
                            (ev_id, eid, val),
                        )
                        existing_votes[eid] = val.lower()

            # Clean boilerplate rationales on this event
            for r in conn.execute(
                "SELECT rowid AS _rid, rationale_summary FROM entity_actions WHERE event_id = ?",
                (ev_id,),
            ).fetchall():
                if BOILERPLATE_RE.match((r["rationale_summary"] or "").strip()):
                    conn.execute("UPDATE entity_actions SET rationale_summary = '' WHERE rowid = ?", (r["_rid"],))

            details = {}
            if ev["summary_details_json"]:
                try:
                    details = json.loads(ev["summary_details_json"])
                except Exception:
                    details = {}
            details["stage_label"] = stage_label
            details["amendment_file_id"] = best_block["file_id"]
            conn.execute(
                "UPDATE events SET summary_details_json = ? WHERE event_id = ?",
                (json.dumps(details, ensure_ascii=False), ev_id),
            )
            repaired_events += 1

    conn.commit()
    return repaired_events


def _extract_relevant_excerpt(raw_text: str, title: str, file_id: str = "", window: int = 3400) -> str:
    if not raw_text:
        return ""
    if len(raw_text) <= window:
        return raw_text
    needles = []
    if file_id:
        needles.append(file_id)
    m_code = re.search(r"\b\d{2}-\d{3,4}\b|\b(?:Ord|Res|Bill)[\.\s#]*\d[\w-]*\b", title or "", re.I)
    if m_code:
        needles.append(m_code.group(0))
    words = [w for w in re.findall(r"[A-Za-z0-9]{4,}", title or "") if w.lower() not in {"mayor", "proposed", "city", "council", "ordinance", "resolution"}]
    if words:
        needles.append(" ".join(words[:3]))
        needles.append(words[0])

    for n in needles:
        idx = raw_text.lower().find(n.lower())
        if idx != -1:
            start = max(0, idx - 600)
            return raw_text[start : start + window]
    return raw_text[:window]


def _call_ollama_enrichment(title: str, topic: str, outcome: str, excerpt: str) -> Optional[Dict[str, Any]]:
    prompt = f"""You are a nonpartisan municipal records analyst. Read ONLY the official record excerpt below and return strict JSON.
NEVER invent dollar amounts, impacts, or quotes not supported by the excerpt. If the excerpt is purely procedural (e.g., only a title and roll call with no debate or line-item details), leave arrays empty rather than guessing.

Measure Title: {title}
Topic: {topic}
Outcome: {outcome}

Official Record Excerpt:
\"\"\"{excerpt}\"\"\"

Return a single JSON object with these exact keys:
{{
  "plain_summary": "2-3 clear, neutral sentences explaining what this measure or budget action does.",
  "fiscal_scope": "Exact dollar figure or funding source if explicitly stated in the excerpt, otherwise empty string.",
  "high_level_topics": ["3 to 5 concise topic labels grounded in the excerpt, e.g. Utilities & Rates, Housing, Public Safety"],
  "potential_impacts": ["2 to 3 short, neutral bullets on who or what this could affect, grounded ONLY in the excerpt"],
  "key_comments": ["Up to 3 concise summaries of substantive council/staff remarks recorded in the excerpt, or empty list if none"],
  "public_comment_themes": ["Up to 3 neutral themes from public testimony/hearings in the excerpt without naming private residents, or empty list if none"]
}}"""
    try:
        resp = requests.post(
            OLLAMA_URL,
            json={
                "model": OLLAMA_MODEL,
                "prompt": prompt,
                "format": "json",
                "stream": False,
                "options": {"temperature": 0.1, "num_ctx": 4096},
            },
            timeout=90,
        )
        resp.raise_for_status()
        data = json.loads(resp.json().get("response", "{}"))
        if not isinstance(data, dict):
            return None
        return {
            "plain_summary": _clean_text(str(data.get("plain_summary") or ""))[:600],
            "fiscal_scope": _clean_text(str(data.get("fiscal_scope") or ""))[:140],
            "high_level_topics": [_clean_text(str(x))[:60] for x in (data.get("high_level_topics") or []) if _clean_text(str(x))][:5],
            "potential_impacts": [_clean_text(str(x))[:220] for x in (data.get("potential_impacts") or []) if _clean_text(str(x))][:3],
            "key_comments": [_clean_text(str(x))[:220] for x in (data.get("key_comments") or []) if _clean_text(str(x))][:4],
            "public_comment_themes": [_clean_text(str(x))[:200] for x in (data.get("public_comment_themes") or []) if _clean_text(str(x))][:3],
        }
    except Exception as exc:
        print(f"  [WARN] Ollama call failed for {title[:50]}: {exc}")
        return None


def main() -> None:
    parser = argparse.ArgumentParser(description="Enrich budget/high-impact bill summaries and comments.")
    parser.add_argument("--db", default="core_civic.db")
    parser.add_argument("--use-ollama", action="store_true", help="Run local Ollama extraction on selected events")
    parser.add_argument("--limit", type=int, default=15, help="Max events to enrich with Ollama per run")
    parser.add_argument("--min-impact", type=float, default=60.0)
    parser.add_argument("--force", action="store_true", help="Re-enrich events that already have summary_details_json")
    args = parser.parse_args()

    conn = sqlite3.connect(args.db)
    conn.row_factory = sqlite3.Row

    repaired = repair_multi_amendment_rollcalls(conn)
    print(f"[REPAIR] Multi-amendment labels & roll calls repaired: {repaired}")

    if args.use_ollama:
        where_extra = "" if args.force else "AND (e.summary_details_json IS NULL OR e.summary_details_json NOT LIKE '%potential_impacts%')"
        candidates = conn.execute(
            f"""
            SELECT e.event_id, e.title, e.topic, e.outcome, e.plain_summary, e.impact_score,
                   e.summary_details_json, d.raw_text
            FROM events e
            JOIN documents d ON d.doc_id = e.doc_id
            WHERE LENGTH(COALESCE(d.raw_text, '')) >= 400
              AND (
                    LOWER(COALESCE(e.topic, '')) LIKE '%budget%'
                 OR LOWER(COALESCE(e.title, '')) LIKE '%budget%'
                 OR LOWER(COALESCE(e.title, '')) LIKE '%amendment%'
                 OR LOWER(COALESCE(e.title, '')) LIKE '%appropriation%'
                 OR COALESCE(e.impact_score, 0) >= ?
              )
              {where_extra}
            ORDER BY
              CASE WHEN LOWER(COALESCE(e.topic, '') || ' ' || COALESCE(e.title, '')) LIKE '%budget%' THEN 0 ELSE 1 END,
              COALESCE(e.impact_score, 0) DESC,
              e.meeting_date DESC
            LIMIT ?
            """,
            (args.min_impact, args.limit),
        ).fetchall()

        enriched = 0
        for row in candidates:
            existing = {}
            if row["summary_details_json"]:
                try:
                    existing = json.loads(row["summary_details_json"])
                except Exception:
                    existing = {}
            excerpt = _extract_relevant_excerpt(row["raw_text"], row["title"], existing.get("amendment_file_id", ""))
            res = _call_ollama_enrichment(row["title"], row["topic"] or "General", row["outcome"] or "", excerpt)
            if not res:
                continue

            merged = {**existing, **res}
            # Preserve richer plain_summary if current one is missing or generic
            new_plain = row["plain_summary"]
            if res["plain_summary"] and (
                not new_plain
                or len(new_plain) < 95
                or "voted to approve amendments" in new_plain.lower()
                or "voted to reject amendments" in new_plain.lower()
            ):
                new_plain = res["plain_summary"]

            conn.execute(
                "UPDATE events SET plain_summary = ?, summary_details_json = ? WHERE event_id = ?",
                (new_plain, json.dumps(merged, ensure_ascii=False), row["event_id"]),
            )
            conn.commit()
            enriched += 1
            print(f"  [OK] {row['event_id']} | {row['title'][:55]} | topics={len(res['high_level_topics'])} impacts={len(res['potential_impacts'])} comments={len(res['key_comments'])}")

        print(f"[DONE] Enriched {enriched}/{len(candidates)} events via {OLLAMA_MODEL}")

    conn.close()


if __name__ == "__main__":
    main()
