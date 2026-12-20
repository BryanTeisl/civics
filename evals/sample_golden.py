# evals/sample_golden.py
import argparse
import json
import sqlite3
from pathlib import Path

DB_PATH = Path("core_civic.db")
OUT_PATH = Path("evals/golden_candidates.jsonl")
SAMPLE_LIMIT = 40

DOCS_QUERY_TEMPLATE = """
SELECT
    d.doc_id,
    d.jurisdiction_id,
    j.name AS jurisdiction_name,
    d.doc_type,
    d.title,
    d.meeting_date,
    d.raw_text,
    COUNT(DISTINCT e.event_id) AS event_count,
    SUM(CASE WHEN COALESCE(e.no_count, 0) > 0 OR COALESCE(e.abstain_count, 0) > 0 THEN 1 ELSE 0 END) AS contested_count,
    SUM(CASE WHEN e.qa_status = 'verified' THEN 1 ELSE 0 END) AS verified_count
FROM documents d
JOIN jurisdictions j ON j.ocd_division_id = d.jurisdiction_id
LEFT JOIN events e ON e.doc_id = d.doc_id
WHERE {jur_filter}
  AND d.raw_text IS NOT NULL
  AND LENGTH(d.raw_text) > 1500
GROUP BY d.doc_id
HAVING event_count > 0
ORDER BY
    contested_count DESC,
    verified_count DESC,
    CASE WHEN d.doc_type = 'minutes' THEN 0 ELSE 1 END,
    event_count DESC,
    LENGTH(d.raw_text) DESC
LIMIT ?;
"""

EVENTS_QUERY = """
SELECT
    event_id,
    title,
    event_type,
    topic,
    outcome,
    yes_count,
    no_count,
    abstain_count,
    absent_count,
    tally,
    passage_method,
    plain_summary
FROM events
WHERE doc_id = ?
ORDER BY event_id;
"""

ACTIONS_QUERY = """
SELECT
    ea.event_id,
    en.name AS member_name,
    ea.action_type,
    ea.value,
    ea.verbatim_quote
FROM entity_actions ea
JOIN entities en ON en.ocd_person_id = ea.entity_id
JOIN events e ON e.event_id = ea.event_id
WHERE e.doc_id = ?
ORDER BY ea.event_id, ea.action_id;
"""


def main() -> None:
    parser = argparse.ArgumentParser(description="Sample diverse golden eval candidates from core_civic.db.")
    parser.add_argument("--db", type=Path, default=DB_PATH)
    parser.add_argument("--out", type=Path, default=OUT_PATH)
    parser.add_argument("--limit", type=int, default=SAMPLE_LIMIT)
    parser.add_argument("--all-jurisdictions", action="store_true", help="Sample across all active jurisdictions (not just Fort Collins/Poudre)")
    parser.add_argument("--max-per-jur", type=int, default=3, help="Max docs per jurisdiction when --all-jurisdictions is set")
    args = parser.parse_args()

    conn = sqlite3.connect(args.db)
    conn.row_factory = sqlite3.Row

    jur_filter = "j.status = 'active'" if args.all_jurisdictions else "(LOWER(j.name) LIKE '%fort collins%' OR LOWER(j.name) LIKE '%poudre%')"
    query = DOCS_QUERY_TEMPLATE.format(jur_filter=jur_filter)
    raw_rows = conn.execute(query, (args.limit * 4 if args.all_jurisdictions else args.limit,)).fetchall()
    if not raw_rows:
        jurs = [r[0] for r in conn.execute("SELECT name FROM jurisdictions ORDER BY name").fetchall()]
        conn.close()
        print("No matching documents found. Available jurisdictions:", jurs)
        return

    if args.all_jurisdictions:
        rows = []
        per_jur: dict[str, int] = {}
        for r in raw_rows:
            jid = r["jurisdiction_id"]
            if per_jur.get(jid, 0) >= args.max_per_jur:
                continue
            per_jur[jid] = per_jur.get(jid, 0) + 1
            rows.append(r)
            if len(rows) >= args.limit:
                break
    else:
        rows = list(raw_rows[: args.limit])

    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("w", encoding="utf-8") as f:
        for row in rows:
            events = [dict(r) for r in conn.execute(EVENTS_QUERY, (row["doc_id"],)).fetchall()]
            votes = [dict(r) for r in conn.execute(ACTIONS_QUERY, (row["doc_id"],)).fetchall()]
            roster_names = [
                r[0]
                for r in conn.execute(
                    "SELECT name FROM entities WHERE jurisdiction_id = ? AND COALESCE(active,1)=1 ORDER BY name",
                    (row["jurisdiction_id"],),
                ).fetchall()
            ]

            record = {
                "vars": {
                    "doc_id": row["doc_id"],
                    "jurisdiction_id": row["jurisdiction_id"],
                    "jurisdiction_name": row["jurisdiction_name"],
                    "doc_type": row["doc_type"],
                    "meeting_date": row["meeting_date"],
                    "title": row["title"],
                    "roster_names": roster_names,
                    "roster_hint": ", ".join(roster_names),
                    "source_text": row["raw_text"][:12000],
                },
                # Pre-populated from current DB output; verify/fix against source_text
                "expected": {
                    "_verified": False,
                    "events": events,
                    "votes": votes,
                },
            }
            f.write(json.dumps(record, ensure_ascii=False) + "\n")

    conn.close()
    print(f"Wrote {len(rows)} candidates to {args.out}")
    for r in rows[:8]:
        print(
            f"  doc_id={r['doc_id']} | {r['jurisdiction_name']} | {r['doc_type']} | "
            f"events={r['event_count']} | contested={r['contested_count']} | {r['meeting_date']}"
        )


if __name__ == "__main__":
    main()