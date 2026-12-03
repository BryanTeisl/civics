"""QA Trust Calibration & False-Warning Cleanup (scripts/calibrate_qa_trust.py).

Applies objective QA rules aligned with worker.py reconciliation:
- `verified`:
  - Valid ISO meeting date (`YYYY-MM-DD`)
  - Substantive title (len >= 6, not an outcome-only junk string)
  - Valid recorded outcome or tally
  - Named individual votes do not exceed stated tallies in any bucket
    (partial roll-call captures and unattributed absences remain `verified`)
- `needs_review`:
  - Missing/invalid date, junk/empty title, impossible tally, missing outcome+tally
  - True vote-tally contradiction: named votes exceed stated yes/no/abstain/absent count
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent

ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
JUNK_TITLE_RE = re.compile(
    r"^(adopted|passed|approved|failed|denied|carried|tabled|motion\s+carried|unanimous|consent|roll\s+call|minutes)[\s:\-\(\)\d/]*$",
    re.IGNORECASE,
)


def _normalize_vote_bucket(raw_val: str) -> str | None:
    val = " ".join((raw_val or "").strip().lower().split())
    if not val:
        return None
    if val in {"yes", "aye", "yea", "for", "approve", "approved", "in favor"} or val.startswith(("yes ", "aye ")):
        return "yes"
    if val in {"no", "nay", "against", "opposed", "oppose", "denied"} or val.startswith(("no ", "nay ")):
        return "no"
    if any(tok in val for tok in ("abstain", "recus", "conflict", "not voting")):
        return "abstain"
    if any(tok in val for tok in ("absent", "excused", "not present", "away")):
        return "absent"
    return None


def evaluate_event_qa(
    meeting_date: str,
    title: str,
    outcome: str,
    yes_count: int,
    no_count: int,
    named_yes: int,
    named_no: int,
    roster_size: int,
    abstain_count: int = 0,
    absent_count: int = 0,
    named_abstain: int = 0,
    named_absent: int = 0,
) -> Tuple[str, List[str]]:
    """Returns ('verified' | 'needs_review', [reason_codes])."""
    reasons: List[str] = []
    dt = (meeting_date or "").strip()
    t = (title or "").strip()
    out = (outcome or "").strip().lower()
    y = int(yes_count or 0)
    n = int(no_count or 0)
    ab = int(abstain_count or 0)
    ms = int(absent_count or 0)
    ny = int(named_yes or 0)
    nn = int(named_no or 0)
    nab = int(named_abstain or 0)
    nms = int(named_absent or 0)

    if not ISO_DATE_RE.match(dt):
        reasons.append("invalid_or_missing_date")

    if len(t) < 6 or JUNK_TITLE_RE.match(t):
        reasons.append("junk_or_empty_title")

    max_plausible = max(roster_size * 2, 25) if roster_size > 0 else 25
    if y < 0 or n < 0 or ab < 0 or ms < 0 or (y + n) > max_plausible:
        reasons.append("impossible_tally")

    # Contradictory named-vote math: partial roll-call capture (recorded <= stated)
    # is allowed, but any bucket where named votes exceed stated tally is flagged.
    stated_total = y + n + ab + ms
    named_total = ny + nn + nab + nms
    if named_total > 0 and stated_total > 0:
        if ny > y or nn > n or nab > ab or nms > ms:
            reasons.append("named_votes_exceed_tally")

    recognized_outcomes = {
        "passed", "adopted", "approved", "failed", "denied", "tabled",
        "continued", "withdrawn", "consent", "voice vote", "recorded", "referred",
    }
    if y == 0 and n == 0 and not any(tok in out for tok in recognized_outcomes):
        reasons.append("missing_outcome_and_tally")

    status = "needs_review" if reasons else "verified"
    return status, reasons


def calibrate_database_qa(db_path: Path, apply: bool = False) -> Dict[str, Any]:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        ev_cols = {r[1] for r in conn.execute("PRAGMA table_info(events)").fetchall()}
        if "qa_status" not in ev_cols:
            return {"error": "events.qa_status column missing"}
        has_notes = "qa_notes" in ev_cols

        roster_counts = {
            r["jurisdiction_id"]: int(r["cnt"])
            for r in conn.execute(
                "SELECT jurisdiction_id, COUNT(*) AS cnt FROM entities WHERE COALESCE(active, 1) = 1 GROUP BY jurisdiction_id"
            ).fetchall()
        }

        ea_cols = {r[1] for r in conn.execute("PRAGMA table_info(entity_actions)").fetchall()}
        ea_sql = (
            "SELECT event_id, value AS vote_val FROM entity_actions WHERE LOWER(COALESCE(action_type, '')) = 'vote'"
            if "value" in ea_cols
            else "SELECT event_id, action_type AS vote_val FROM entity_actions"
        )

        vote_counts: Dict[str, List[int]] = {}
        for r in conn.execute(ea_sql).fetchall():
            bucket = _normalize_vote_bucket(r["vote_val"] or "")
            if not bucket:
                continue
            quad = vote_counts.setdefault(r["event_id"], [0, 0, 0, 0])
            if bucket == "yes":
                quad[0] += 1
            elif bucket == "no":
                quad[1] += 1
            elif bucket == "abstain":
                quad[2] += 1
            elif bucket == "absent":
                quad[3] += 1

        abstain_expr = "COALESCE(abstain_count, 0) AS abstain_count" if "abstain_count" in ev_cols else "0 AS abstain_count"
        absent_expr = "COALESCE(absent_count, 0) AS absent_count" if "absent_count" in ev_cols else "0 AS absent_count"
        rows = conn.execute(
            f"""
            SELECT event_id, jurisdiction_id, meeting_date, title, outcome,
                   COALESCE(yes_count, 0) AS yes_count,
                   COALESCE(no_count, 0) AS no_count,
                   {abstain_expr},
                   {absent_expr},
                   COALESCE(qa_status, 'unverified') AS qa_status
            FROM events
            """
        ).fetchall()

        before_counts: Dict[str, int] = {}
        after_counts: Dict[str, int] = {}
        reason_tally: Dict[str, int] = {}
        updates: List[Tuple[Any, ...]] = []

        for r in rows:
            old_qa = r["qa_status"]
            before_counts[old_qa] = before_counts.get(old_qa, 0) + 1

            ny, nn, nab, nms = vote_counts.get(r["event_id"], [0, 0, 0, 0])
            new_qa, reasons = evaluate_event_qa(
                meeting_date=r["meeting_date"],
                title=r["title"],
                outcome=r["outcome"],
                yes_count=r["yes_count"],
                no_count=r["no_count"],
                named_yes=ny,
                named_no=nn,
                roster_size=roster_counts.get(r["jurisdiction_id"], 0),
                abstain_count=r["abstain_count"],
                absent_count=r["absent_count"],
                named_abstain=nab,
                named_absent=nms,
            )
            after_counts[new_qa] = after_counts.get(new_qa, 0) + 1
            for rs in reasons:
                reason_tally[rs] = reason_tally.get(rs, 0) + 1

            note_str = ""
            if "named_votes_exceed_tally" in reasons:
                note_str = (
                    f"tally_contradiction: stated={r['yes_count']}-{r['no_count']}-{r['abstain_count']}-{r['absent_count']} "
                    f"vs recorded={ny}-{nn}-{nab}-{nms}"
                )
            elif reasons:
                note_str = "; ".join(reasons)

            if new_qa != old_qa or (has_notes and note_str):
                if has_notes:
                    updates.append((new_qa, note_str, r["event_id"]))
                else:
                    updates.append((new_qa, r["event_id"]))

        if apply and updates:
            if has_notes:
                conn.executemany("UPDATE events SET qa_status = ?, qa_notes = ? WHERE event_id = ?", updates)
            else:
                conn.executemany("UPDATE events SET qa_status = ? WHERE event_id = ?", updates)
            conn.commit()

        return {
            "mode": "APPLY" if apply else "DRY_RUN",
            "total_events": len(rows),
            "changed": len(updates),
            "before": before_counts,
            "after": after_counts,
            "needs_review_reasons": reason_tally,
        }
    finally:
        conn.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Calibrate CivicPulse QA trust statuses.")
    parser.add_argument("--db", default="core_civic.db")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    res = calibrate_database_qa(Path(args.db), apply=args.apply)
    print(json.dumps(res, indent=2))


if __name__ == "__main__":
    main()
