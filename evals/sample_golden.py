# evals/sample_golden.py
import json
import sqlite3
from pathlib import Path

DB_PATH = Path("core_civic.db")
OUT_PATH = Path("evals/golden_candidates.jsonl")
SAMPLE_LIMIT = 40

DOCS_QUERY = """
SELECT
    d.doc_id,
    d.jurisdiction_id,
    j.name AS jurisdiction_name,
    d.doc_type,
    d.title,
    d.meeting_date,
    d.raw_text,
    COUNT(DISTINCT e.event_id) AS event_count,
    SUM(CASE WHEN COALESCE(e.no_count, 0) > 0 OR COALESCE(e.abstain_count, 0) > 0 THEN 1 ELSE 0 END) AS contested_count
FROM documents d
JOIN jurisdictions j ON j.ocd_division_id = d.jurisdiction_id
LEFT JOIN events e ON e.doc_id = d.doc_id
WHERE (LOWER(j.name) LIKE '%fort collins%' OR LOWER(j.name) LIKE '%poudre%')
  AND d.raw_text IS NOT NULL
  AND LENGTH(d.raw_text) > 1500
GROUP BY d.doc_id
ORDER BY
    contested_count DESC,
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
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row

    rows = conn.execute(DOCS_QUERY, (SAMPLE_LIMIT,)).fetchall()
    if not rows:
        jurs = [r[0] for r in conn.execute("SELECT name FROM jurisdictions ORDER BY name").fetchall()]
        conn.close()
        print("No matching documents found. Available jurisdictions:", jurs)
        return

    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    with OUT_PATH.open("w", encoding="utf-8") as f:
        for row in rows:
            events = [dict(r) for r in conn.execute(EVENTS_QUERY, (row["doc_id"],)).fetchall()]
            votes = [dict(r) for r in conn.execute(ACTIONS_QUERY, (row["doc_id"],)).fetchall()]

            record = {
                "vars": {
                    "doc_id": row["doc_id"],
                    "jurisdiction_id": row["jurisdiction_id"],
                    "jurisdiction_name": row["jurisdiction_name"],
                    "doc_type": row["doc_type"],
                    "meeting_date": row["meeting_date"],
                    "title": row["title"],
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
    print(f"Wrote {len(rows)} candidates to {OUT_PATH}")
    for r in rows[:5]:
        print(
            f"  doc_id={r['doc_id']} | {r['jurisdiction_name']} | {r['doc_type']} | "
            f"events={r['event_count']} | contested={r['contested_count']} | {r['meeting_date']}"
        )


if __name__ == "__main__":
    main()