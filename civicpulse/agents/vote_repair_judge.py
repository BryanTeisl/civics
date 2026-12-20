"""Targeted Evaluator-Gated QA Vote Repair Judge (civicpulse/agents/vote_repair_judge.py).

Targets events flagged as `needs_review` (especially `named_votes_exceed_tally` /
`tally_contradiction`), extracts ONLY the local source-document snippet around that
motion, asks a local Ollama judge model to reconcile the true tally & roll call
strictly from the text, and ONLY writes the repair to SQLite if every deterministic
grounding and QA check passes (`qa_status == 'verified'`).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import requests

from civicpulse.agents.flash_fallback import call_gemini_flash, get_flash_model_name, is_flash_available
from civicpulse.config import SETTINGS
from civicpulse.pipeline.scoring_spec import calculate_auditable_impact
from civicpulse.pipeline.validators import (
    clean_person_name,
    is_grounded_in_text,
    is_hard_synthetic_name,
    match_vote_to_active_roster,
)
from civicpulse.pipeline.worker import _is_pivotal_vote, _normalize_vote_value

VALID_OUTCOMES = frozenset({"Passed", "Failed", "Tabled", "Recorded"})
BILL_ID_RE = re.compile(
    r"\b(?:ordinance|resolution|council\s+bill|bill|item)\s+(?:no\.?\s*)?([A-Z0-9][A-Z0-9\-\.]{1,18})",
    re.IGNORECASE,
)
STOPWORDS = frozenset({
    "the", "and", "for", "with", "that", "from", "this", "into", "city", "town",
    "county", "council", "board", "reading", "first", "second", "public", "hearing",
    "ordinance", "resolution", "approving", "amending", "authorizing", "adopting",
    "consideration", "approval", "series", "section", "article", "chapter",
})

JudgeCallable = Callable[[str, str], str]


def find_event_context_snippet(raw_text: str, title: str, window_chars: int = 3500) -> str:
    """Locates the paragraph/window in raw_text most likely containing this event's vote."""
    text = (raw_text or "").strip()
    if not text:
        return ""
    if len(text) <= window_chars:
        return text

    low_text = text.lower()
    t = (title or "").strip()
    hit_pos: Optional[int] = None

    # 1. Exact bill / ordinance / resolution number match
    for m in BILL_ID_RE.finditer(t):
        needle = m.group(0).lower().strip()
        pos = low_text.find(needle)
        if pos != -1:
            hit_pos = pos
            break
        code = m.group(1).lower().strip()
        if len(code) >= 3:
            pos2 = low_text.find(code)
            if pos2 != -1:
                hit_pos = pos2
                break

    # 2. Distinctive title phrase match
    if hit_pos is None and t:
        words = [w for w in re.findall(r"[a-z0-9]{4,}", t.lower()) if w not in STOPWORDS]
        for size in (3, 2, 1):
            if len(words) < size:
                continue
            for i in range(0, min(len(words) - size + 1, 6)):
                phrase = " ".join(words[i : i + size])
                pos = low_text.find(phrase)
                if pos != -1:
                    hit_pos = pos
                    break
            if hit_pos is not None:
                break

    if hit_pos is None:
        return text[:window_chars]

    lead = min(600, window_chars // 4)
    start = max(0, hit_pos - lead)
    end = min(len(text), start + window_chars)
    return text[start:end]


def _default_ollama_judge(prompt: str, model: str) -> str:
    resp = requests.post(
        SETTINGS.ollama_url,
        json={
            "model": model,
            "prompt": prompt,
            "stream": False,
            "format": "json",
            "keep_alive": "10m",
            "options": {
                "temperature": 0.0,
                "num_ctx": int(os.getenv("OLLAMA_NUM_CTX", "4096")),
                "num_predict": 1024,
            },
        },
        timeout=int(os.getenv("OLLAMA_TIMEOUT", "300")),
    )
    resp.raise_for_status()
    return str(resp.json().get("response") or "{}")


def build_repair_prompt(
    *,
    title: str,
    meeting_date: str,
    current_counts: Tuple[int, int, int, int],
    current_outcome: str,
    current_votes: Sequence[Dict[str, str]],
    roster_names: Sequence[str],
    snippet: str,
) -> str:
    votes_preview = ", ".join(f"{v['name']}={v['value']}" for v in current_votes[:20]) or "(none)"
    roster_hint = ", ".join(roster_names) if roster_names else "Unknown"
    return (
        "You are a strict civic records QA verifier. Reconcile a vote tally contradiction "
        "using ONLY the official meeting minutes excerpt below.\n\n"
        f"ITEM TITLE: {title}\n"
        f"MEETING DATE: {meeting_date}\n"
        f"CURRENT CONFLICTING EXTRACTION: outcome={current_outcome}, "
        f"counts=(yes={current_counts[0]}, no={current_counts[1]}, abstain={current_counts[2]}, absent={current_counts[3]}), "
        f"named_votes=[{votes_preview}]\n"
        f"ACTIVE ROSTER: {roster_hint}\n\n"
        "RULES:\n"
        "1. Read the excerpt carefully. Return ONLY valid JSON with keys:\n"
        "   - found_in_excerpt (bool): false if this item's vote is NOT in the excerpt\n"
        "   - outcome ('Passed'|'Failed'|'Tabled'|'Recorded')\n"
        "   - yes_count (int), no_count (int), abstain_count (int), absent_count (int)\n"
        "   - votes (list of {name, vote} where vote is 'Yes'|'No'|'Abstain'|'Absent')\n"
        "   - reason (short 1-sentence explanation of what was fixed)\n"
        "2. NEVER invent votes or copy meeting-level roll-call attendance unless those members actually voted on THIS item.\n"
        "3. Every bucket in 'votes' MUST satisfy: count(Yes) <= yes_count, count(No) <= no_count, "
        "count(Abstain) <= abstain_count, count(Absent) <= absent_count.\n"
        "4. If the item passed by voice/consent vote without individual member names, return votes=[].\n\n"
        f"OFFICIAL MINUTES EXCERPT:\n{snippet}"
    )


def evaluate_repaired_vote(
    proposed: Dict[str, Any],
    *,
    snippet: str,
    active_entities: Sequence[Dict[str, Any]],
) -> Tuple[bool, Dict[str, Any], str]:
    """Deterministic evaluator gate: verifies grounding, roster FK, and tally math before DB write."""
    if not isinstance(proposed, dict):
        return False, {}, "non_dict_response"
    if proposed.get("found_in_excerpt") is False:
        return False, {}, "not_found_in_excerpt"

    outcome = str(proposed.get("outcome") or "").strip()
    if outcome not in VALID_OUTCOMES:
        return False, {}, f"invalid_outcome:{outcome}"

    try:
        yes_c = int(proposed.get("yes_count") or 0)
        no_c = int(proposed.get("no_count") or 0)
        abs_c = int(proposed.get("abstain_count") or 0)
        miss_c = int(proposed.get("absent_count") or 0)
    except (TypeError, ValueError):
        return False, {}, "non_integer_counts"

    roster_size = len(active_entities)
    max_plausible = max(roster_size * 2, 25) if roster_size > 0 else 25
    if min(yes_c, no_c, abs_c, miss_c) < 0 or (yes_c + no_c) > max_plausible:
        return False, {}, "impossible_tally"

    raw_votes = proposed.get("votes") or []
    if not isinstance(raw_votes, list):
        return False, {}, "votes_not_list"

    resolved: List[Dict[str, Any]] = []
    seen_eids: set[str] = set()
    for v in raw_votes:
        if not isinstance(v, dict):
            continue
        raw_name = str(v.get("name") or "").strip()
        vote_val = _normalize_vote_value(str(v.get("vote") or ""))
        if not raw_name or not vote_val:
            return False, {}, f"invalid_vote_row:{raw_name}"
        if is_hard_synthetic_name(raw_name):
            return False, {}, f"synthetic_voter:{raw_name}"
        eid = match_vote_to_active_roster(raw_name, active_entities)
        if not eid:
            return False, {}, f"unmatched_roster_voter:{raw_name}"
        if not is_grounded_in_text(clean_person_name(raw_name), snippet):
            return False, {}, f"ungrounded_voter:{raw_name}"
        if eid in seen_eids:
            continue
        seen_eids.add(eid)
        resolved.append({"entity_id": eid, "name": clean_person_name(raw_name), "vote_val": vote_val})

    r_yes = sum(1 for x in resolved if x["vote_val"] == "Yes")
    r_no = sum(1 for x in resolved if x["vote_val"] == "No")
    r_abs = sum(1 for x in resolved if x["vote_val"] == "Abstain")
    r_miss = sum(1 for x in resolved if x["vote_val"] == "Absent")

    if r_yes > yes_c or r_no > no_c or r_abs > abs_c or r_miss > miss_c:
        return (
            False,
            {},
            f"repaired_votes_still_exceed_tally:({r_yes},{r_no},{r_abs},{r_miss})>({yes_c},{no_c},{abs_c},{miss_c})",
        )

    cleaned = {
        "outcome": outcome,
        "yes_count": yes_c,
        "no_count": no_c,
        "abstain_count": abs_c,
        "absent_count": miss_c,
        "votes": resolved,
        "reason": str(proposed.get("reason") or "").strip()[:200],
    }
    return True, cleaned, "ok"


def repair_needs_review_events(
    db_path: Path | str = "core_civic.db",
    *,
    limit: int = 10,
    jurisdiction_id: Optional[str] = None,
    model: Optional[str] = None,
    dry_run: bool = False,
    enable_flash_fallback: bool = True,
    llm_fn: Optional[JudgeCallable] = None,
    flash_fn: Optional[Callable[[str], Optional[str]]] = None,
) -> Dict[str, Any]:
    """Runs Local Ollama -> Evaluate -> Gemini Flash fallback on needs_review events."""
    judge_model = model or os.getenv("OLLAMA_JUDGE_MODEL") or SETTINGS.ollama_model
    call_llm = llm_fn or _default_ollama_judge
    call_flash = flash_fn or (lambda p: call_gemini_flash(p, json_mode=True))
    can_escalate_flash = bool(enable_flash_fallback) and (flash_fn is not None or is_flash_available())

    conn = sqlite3.connect(str(db_path), timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA busy_timeout=15000;")

    stats: Dict[str, Any] = {
        "model": judge_model,
        "flash_fallback_enabled": can_escalate_flash,
        "dry_run": bool(dry_run),
        "inspected": 0,
        "repaired": 0,
        "repaired_local": 0,
        "repaired_flash": 0,
        "rejected_by_eval": 0,
        "skipped_no_source": 0,
        "errors": 0,
        "details": [],
    }

    try:
        clauses = ["e.qa_status = 'needs_review'", "e.doc_id IS NOT NULL"]
        params: List[Any] = []
        if jurisdiction_id:
            clauses.append("e.jurisdiction_id = ?")
            params.append(jurisdiction_id)
        params.append(max(1, int(limit)))

        rows = conn.execute(
            f"""
            SELECT e.event_id, e.jurisdiction_id, e.doc_id, e.meeting_date, e.title,
                   e.event_type, e.outcome, e.yes_count, e.no_count, e.abstain_count, e.absent_count,
                   d.raw_text
            FROM events e
            JOIN documents d ON d.doc_id = e.doc_id
            WHERE {' AND '.join(clauses)}
            ORDER BY COALESCE(e.meeting_date, '') DESC, e.rowid DESC
            LIMIT ?
            """,
            params,
        ).fetchall()

        roster_cache: Dict[str, List[Dict[str, Any]]] = {}

        for row in rows:
            stats["inspected"] += 1
            ev = dict(row)
            jid = ev["jurisdiction_id"]
            raw_text = str(ev.get("raw_text") or "").strip()
            if not raw_text:
                stats["skipped_no_source"] += 1
                continue

            if jid not in roster_cache:
                roster_cache[jid] = [
                    dict(r)
                    for r in conn.execute(
                        "SELECT ocd_person_id, name, active FROM entities "
                        "WHERE jurisdiction_id = ? AND COALESCE(active, 1) = 1",
                        (jid,),
                    ).fetchall()
                ]
            active_entities = roster_cache[jid]
            roster_names = [e["name"] for e in active_entities]

            cur_votes = [
                dict(v)
                for v in conn.execute(
                    """
                    SELECT COALESCE(en.name, a.entity_id) AS name, a.value
                    FROM entity_actions a
                    LEFT JOIN entities en ON en.ocd_person_id = a.entity_id
                    WHERE a.event_id = ? AND LOWER(COALESCE(a.action_type, 'vote')) = 'vote'
                    """,
                    (ev["event_id"],),
                ).fetchall()
            ]

            snippet = find_event_context_snippet(raw_text, ev["title"] or "")
            prompt = build_repair_prompt(
                title=ev["title"] or "",
                meeting_date=ev["meeting_date"] or "",
                current_counts=(
                    int(ev.get("yes_count") or 0),
                    int(ev.get("no_count") or 0),
                    int(ev.get("abstain_count") or 0),
                    int(ev.get("absent_count") or 0),
                ),
                current_outcome=str(ev.get("outcome") or "Recorded"),
                current_votes=cur_votes,
                roster_names=roster_names,
                snippet=snippet,
            )

            used_model = judge_model
            used_flash = False
            ok = False
            cleaned: Dict[str, Any] = {}
            eval_reason = ""

            # Tier 1: Local Ollama -> Evaluate
            try:
                raw_resp = call_llm(prompt, judge_model)
                proposed = json.loads(raw_resp)
                ok, cleaned, eval_reason = evaluate_repaired_vote(
                    proposed, snippet=snippet, active_entities=active_entities
                )
            except Exception as exc:
                eval_reason = f"local_error:{str(exc)[:120]}"

            # Tier 2: Escalate to Gemini Flash free tier ONLY if local failed evaluation
            if not ok and can_escalate_flash:
                try:
                    flash_raw = call_flash(prompt)
                    if flash_raw:
                        flash_proposed = json.loads(flash_raw)
                        ok_f, cleaned_f, eval_reason_f = evaluate_repaired_vote(
                            flash_proposed, snippet=snippet, active_entities=active_entities
                        )
                        if ok_f:
                            ok, cleaned, eval_reason = True, cleaned_f, "ok"
                            used_model = f"gemini_flash:{get_flash_model_name()}"
                            used_flash = True
                        else:
                            eval_reason = f"local({eval_reason}) -> flash({eval_reason_f})"
                except Exception as exc:
                    eval_reason = f"local({eval_reason}) -> flash_err({str(exc)[:100]})"

            if not ok:
                if eval_reason.startswith("local_error:") and not can_escalate_flash:
                    stats["errors"] += 1
                    stats["details"].append({
                        "event_id": ev["event_id"],
                        "status": "error",
                        "reason": eval_reason,
                    })
                else:
                    stats["rejected_by_eval"] += 1
                    stats["details"].append({
                        "event_id": ev["event_id"],
                        "status": "rejected_by_eval",
                        "reason": eval_reason,
                    })
                continue

            if not dry_run:
                yc, nc, ac, mc = (
                    cleaned["yes_count"],
                    cleaned["no_count"],
                    cleaned["abstain_count"],
                    cleaned["absent_count"],
                )
                margin = abs(yc - nc)
                impact = calculate_auditable_impact(
                    event_type=ev.get("event_type") or "motion",
                    yes_count=yc,
                    no_count=nc,
                    abstain_count=ac,
                    expected_body_size=len(active_entities) or 7,
                    title=ev.get("title") or "",
                ).score
                note = f"repaired_by_judge({used_model}): {cleaned['reason']}".strip()
                with conn:
                    conn.execute(
                        """
                        UPDATE events
                        SET outcome = ?, yes_count = ?, no_count = ?, abstain_count = ?, absent_count = ?,
                            vote_margin = ?, impact_score = ?, qa_status = 'verified', qa_notes = ?
                        WHERE event_id = ?
                        """,
                        (cleaned["outcome"], yc, nc, ac, mc, margin, impact, note, ev["event_id"]),
                    )
                    conn.execute(
                        "DELETE FROM entity_actions WHERE event_id = ? AND LOWER(COALESCE(action_type, 'vote')) = 'vote'",
                        (ev["event_id"],),
                    )
                    for v in cleaned["votes"]:
                        piv = _is_pivotal_vote(v["vote_val"], cleaned["outcome"], yc, nc)
                        conn.execute(
                            """
                            INSERT INTO entity_actions (event_id, entity_id, action_type, value, is_pivotal)
                            VALUES (?, ?, 'vote', ?, ?)
                            """,
                            (ev["event_id"], v["entity_id"], v["vote_val"], piv),
                        )

            stats["repaired"] += 1
            if used_flash:
                stats["repaired_flash"] += 1
            else:
                stats["repaired_local"] += 1
            stats["details"].append({
                "event_id": ev["event_id"],
                "status": "repaired" if not dry_run else "would_repair",
                "model_used": used_model,
                "counts": [cleaned["yes_count"], cleaned["no_count"], cleaned["abstain_count"], cleaned["absent_count"]],
                "votes": len(cleaned["votes"]),
                "reason": cleaned["reason"],
            })
    finally:
        conn.close()

    return stats


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Run evaluator-gated QA Vote Repair Judge on needs_review events.")
    parser.add_argument("--db", default="core_civic.db")
    parser.add_argument("--limit", type=int, default=10)
    parser.add_argument("--jurisdiction", default=None)
    parser.add_argument("--model", default=None, help="Ollama model (default: OLLAMA_JUDGE_MODEL or SETTINGS.ollama_model)")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    res = repair_needs_review_events(
        db_path=args.db,
        limit=args.limit,
        jurisdiction_id=args.jurisdiction,
        model=args.model,
        dry_run=args.dry_run,
    )
    mode = "DRY-RUN" if res["dry_run"] else "APPLIED"
    print(
        f"[VOTE-REPAIR:{mode}] model={res['model']} | inspected={res['inspected']} | "
        f"repaired={res['repaired']} (local={res['repaired_local']}, flash={res['repaired_flash']}) | "
        f"rejected_by_eval={res['rejected_by_eval']} | skipped_no_source={res['skipped_no_source']} | errors={res['errors']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
