"""Personalized Per-Jurisdiction Email Digest Sender (civicpulse/pipeline/send_email_digest.py).

Reads upcoming meetings/previews and recently extracted high-impact votes directly
from `core_civic.db` and `public/data/` (zero RSS dependency) and sends tailored
briefings via Resend's free tier (3,000 emails/month, 100/day).
"""
from __future__ import annotations

from civicpulse.pipeline.digest_pacing import filter_subscribers_for_daily_send

import argparse
import datetime as dt
import html
import json
import os
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import quote

import requests


def load_digest_data(
    db_path: Path,
    public_dir: Path,
    days_back: int = 7,
    days_ahead: int = 14,
) -> Dict[str, Any]:
    """Loads upcoming agendas and recent substantive votes grouped by jurisdiction."""
    today = dt.date.today()
    past_cutoff = (today - dt.timedelta(days=days_back)).isoformat()
    future_cutoff = (today + dt.timedelta(days=days_ahead)).isoformat()

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row

    jur_names = {
        r["ocd_division_id"]: r["name"]
        for r in conn.execute("SELECT ocd_division_id, name FROM jurisdictions").fetchall()
    }

    ev_cols = {r[1] for r in conn.execute("PRAGMA table_info(events)").fetchall()}
    proc_filter = "AND COALESCE(is_procedural, 0) = 0" if "is_procedural" in ev_cols else ""
    summary_expr = "COALESCE(plain_summary, '')" if "plain_summary" in ev_cols else "''"

    events = conn.execute(
        f"""
        SELECT event_id, jurisdiction_id, meeting_date, title, topic, outcome,
               COALESCE(impact_score, 0) AS impact_score,
               {summary_expr} AS plain_summary,
               COALESCE(source_url, '') AS source_url
        FROM events
        WHERE meeting_date >= ? {proc_filter}
        ORDER BY impact_score DESC, meeting_date DESC
        """,
        (past_cutoff,),
    ).fetchall()
    conn.close()

    votes_by_jur: Dict[str, List[Dict[str, Any]]] = {}
    for e in events:
        jid = e["jurisdiction_id"]
        votes_by_jur.setdefault(jid, []).append(
            {
                "event_id": e["event_id"],
                "jurisdiction_id": jid,
                "jurisdiction_name": jur_names.get(jid, jid),
                "meeting_date": str(e["meeting_date"] or "")[:10],
                "title": e["title"] or "",
                "topic": e["topic"] or "General",
                "outcome": e["outcome"] or "Recorded",
                "impact_score": round(float(e["impact_score"] or 0)),
                "plain_summary": e["plain_summary"] or "",
                "source_url": e["source_url"] or "",
            }
        )

    upcoming_by_jur: Dict[str, List[Dict[str, Any]]] = {}
    seen_up = set()
    for fname in ("agenda_previews.json", "upcoming_meetings.json"):
        p = public_dir / "data" / fname
        if not p.exists():
            continue
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
            rows = raw if isinstance(raw, list) else (raw.get("meetings") or raw.get("previews") or [])
        except Exception:
            continue
        for row in rows:
            jid = row.get("jurisdiction_id") or row.get("ocd_division_id")
            mdate = str(row.get("meeting_date") or row.get("date") or "")[:10]
            if not jid or not mdate or mdate < today.isoformat() or mdate > future_cutoff:
                continue
            title = (row.get("meeting_title") or row.get("title") or "Scheduled Meeting").strip()
            key = (jid, mdate, title.lower()[:40])
            if key in seen_up:
                continue
            seen_up.add(key)
            upcoming_by_jur.setdefault(jid, []).append(
                {
                    "jurisdiction_id": jid,
                    "jurisdiction_name": row.get("jurisdiction_name") or jur_names.get(jid, jid),
                    "meeting_date": mdate,
                    "title": title,
                    "source_url": row.get("source_url") or row.get("portal_url") or "",
                    "items": row.get("items") or [],
                }
            )

    for jid in upcoming_by_jur:
        upcoming_by_jur[jid].sort(key=lambda x: x["meeting_date"])

    return {
        "jur_names": jur_names,
        "votes_by_jur": votes_by_jur,
        "upcoming_by_jur": upcoming_by_jur,
    }


def render_subscriber_digest(
    subscriber: Dict[str, Any],
    digest_data: Dict[str, Any],
    site_url: str = "https://civics-d03.pages.dev",
) -> Optional[Dict[str, str]]:
    """Builds personalized HTML & text digest strictly for the subscriber's jurisdictions."""
    jids = subscriber.get("jurisdiction_ids") or []
    if not jids:
        return None

    jur_names = digest_data["jur_names"]
    up_items: List[Dict[str, Any]] = []
    vote_items: List[Dict[str, Any]] = []
    freq = subscriber.get("frequency") or "weekly"

    for jid in jids:
        up_items.extend(digest_data["upcoming_by_jur"].get(jid, [])[:3])
        if freq != "before_vote":
            vote_items.extend(digest_data["votes_by_jur"].get(jid, [])[:4])

    if not up_items and not vote_items:
        return None

    up_items.sort(key=lambda x: x["meeting_date"])
    vote_items.sort(key=lambda x: (-x["impact_score"], x["meeting_date"]))

    base = site_url.rstrip("/")
    token = subscriber.get("unsubscribe_token") or "preview"
    unsub_url = f"{base}/api/unsubscribe?token={quote(token)}"
    selected_labels = [jur_names.get(j, j.split(":")[-1].replace("_", " ").title()) for j in jids]
    lead_city = selected_labels[0]
    subject = f"CivicPulse Briefing: {lead_city}" + (f" + {len(selected_labels) - 1} more" if len(selected_labels) > 1 else "")

    up_html_rows = []
    up_text_rows = []
    for m in up_items[:6]:
        sub_bullets = "".join(
            f"<li style='margin:2px 0;font-size:12px;color:#334155;'>{html.escape(str(it.get('title') if isinstance(it, dict) else it))}</li>"
            for it in (m.get("items") or [])[:3]
        )
        link = m.get("source_url") or f"{base}/#/jur/{quote(m['jurisdiction_id'])}"
        up_html_rows.append(
            f"""
            <div style="background:#ffffff;border:1px solid #dfd3bc;border-radius:10px;padding:12px 14px;margin-bottom:10px;">
              <div style="font-size:11px;font-weight:700;color:#366a8a;text-transform:uppercase;">
                {html.escape(m['meeting_date'])} &bull; {html.escape(m['jurisdiction_name'])}
              </div>
              <div style="font-size:14px;font-weight:700;color:#142834;margin:3px 0 6px;">
                <a href="{html.escape(link)}" style="color:#142834;text-decoration:none;">{html.escape(m['title'])} &nearr;</a>
              </div>
              {f'<ul style="margin:4px 0 0 18px;padding:0;">{sub_bullets}</ul>' if sub_bullets else ''}
            </div>
            """
        )
        up_text_rows.append(f"- [{m['meeting_date']}] {m['jurisdiction_name']}: {m['title']} ({link})")

    vote_html_rows = []
    vote_text_rows = []
    for v in vote_items[:8]:
        bill_url = f"{base}/#/bill/{quote(v['jurisdiction_id'])}/{quote(str(v['event_id']))}"
        summary_p = (
            f"<p style='margin:6px 0 0;font-size:13px;color:#334155;line-height:1.45;'>{html.escape(v['plain_summary'])}</p>"
            if v.get("plain_summary")
            else ""
        )
        vote_html_rows.append(
            f"""
            <div style="background:#ffffff;border:1px solid #dfd3bc;border-radius:10px;padding:12px 14px;margin-bottom:10px;">
              <div style="font-size:11px;color:#64748b;">
                <strong style="color:#1b3b4e;">{html.escape(v['jurisdiction_name'])}</strong>
                &bull; {html.escape(v['meeting_date'])} &bull; {html.escape(v['topic'])}
                &bull; <strong style="color:#c67749;">Impact {v['impact_score']}/100</strong>
              </div>
              <div style="font-size:14px;font-weight:700;color:#142834;margin-top:4px;">
                <a href="{html.escape(bill_url)}" style="color:#1b3b4e;text-decoration:none;">{html.escape(v['title'])}</a>
              </div>
              {summary_p}
              <div style="margin-top:6px;font-size:12px;color:#065f46;font-weight:600;">
                Outcome: {html.escape(v['outcome'])} &bull;
                <a href="{html.escape(bill_url)}" style="color:#366a8a;">View Roll Call &amp; Quotes &rarr;</a>
              </div>
            </div>
            """
        )
        vote_text_rows.append(
            f"- [{v['meeting_date']}] {v['jurisdiction_name']} ({v['outcome']}, Impact {v['impact_score']}/100): {v['title']} -> {bill_url}"
        )

    up_section = (
        '<h2 style="font-size:15px;color:#1b3b4e;margin:0 0 10px;">Before the Vote: Upcoming Agendas</h2>'
        + "".join(up_html_rows)
        if up_html_rows
        else ""
    )
    vote_section = (
        '<h2 style="font-size:15px;color:#1b3b4e;margin:18px 0 10px;">Recent High-Impact Votes &amp; Measures</h2>'
        + "".join(vote_html_rows)
        if vote_html_rows
        else ""
    )

    html_body = f"""<!DOCTYPE html>
<html lang="en">
<body style="margin:0;padding:24px 12px;background:#f3e6cf;font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;color:#142834;">
  <div style="max-width:620px;margin:0 auto;background:#faf5eb;border:1px solid #d6c7ac;border-radius:16px;overflow:hidden;">
    <div style="background:#1b3b4e;color:#faf5eb;padding:20px 24px;">
      <div style="font-size:11px;font-weight:700;letter-spacing:0.08em;text-transform:uppercase;color:#f5d7c4;">CivicPulse Colorado</div>
      <h1 style="margin:4px 0 0;font-size:20px;">Your Local Government Briefing</h1>
      <div style="font-size:12px;color:#dbeafe;margin-top:4px;">Following: {html.escape(', '.join(selected_labels))}</div>
    </div>
    <div style="padding:20px 24px;">
      {up_section}
      {vote_section}
      <div style="margin-top:20px;padding-top:16px;border-top:1px solid #dfd3bc;font-size:12px;color:#64748b;line-height:1.5;">
        Sent by <strong>CivicPulse</strong> &mdash; Free, nonpartisan Colorado local public-record intelligence.<br/>
        <a href="{html.escape(base)}" style="color:#366a8a;">Manage jurisdictions</a> &bull;
        <a href="{html.escape(unsub_url)}" style="color:#c67749;">Unsubscribe in 1 click</a>
      </div>
    </div>
  </div>
</body>
</html>"""

    text_body = "\n".join(
        [
            f"CivicPulse Local Government Briefing ({', '.join(selected_labels)})",
            "",
            "BEFORE THE VOTE — UPCOMING AGENDAS:" if up_text_rows else "",
            *up_text_rows,
            "",
            "RECENT HIGH-IMPACT VOTES & MEASURES:" if vote_text_rows else "",
            *vote_text_rows,
            "",
            f"Explore live: {base}",
            f"Unsubscribe in 1 click: {unsub_url}",
        ]
    ).strip()

    return {
        "to": subscriber["email"],
        "subject": subject,
        "html": html_body,
        "text": text_body,
        "unsubscribe_url": unsub_url,
    }


def fetch_active_subscribers(site_url: str, secret: str, timeout: int = 15) -> List[Dict[str, Any]]:
    url = f"{site_url.rstrip('/')}/api/subscribers"
    r = requests.get(url, headers={"Authorization": f"Bearer {secret}"}, timeout=timeout)
    r.raise_for_status()
    return r.json().get("subscribers") or []


def send_via_resend(email_msg: Dict[str, str], api_key: str, from_email: str) -> Dict[str, Any]:
    r = requests.post(
        "https://api.resend.com/emails",
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        json={
            "from": from_email,
            "to": [email_msg["to"]],
            "subject": email_msg["subject"],
            "html": email_msg["html"],
            "text": email_msg["text"],
            "headers": {
                "List-Unsubscribe": f"<{email_msg['unsubscribe_url']}>",
                "List-Unsubscribe-Post": "List-Unsubscribe=One-Click",
            },
        },
        timeout=20,
    )
    return {"status_code": r.status_code, "ok": r.ok, "body": r.text[:200]}


def main() -> None:
    parser = argparse.ArgumentParser(description="Send personalized per-jurisdiction CivicPulse email digests")
    parser.add_argument("--db", default="core_civic.db")
    parser.add_argument("--public-dir", default="public")
    parser.add_argument("--site-url", default="https://civics-d03.pages.dev")
    parser.add_argument("--days-back", type=int, default=7)
    parser.add_argument("--days-ahead", type=int, default=14)
    parser.add_argument("--test-email", help="Run against a single test recipient instead of fetching D1 subscribers")
    parser.add_argument("--jurisdictions", help="Comma-separated OCD IDs when using --test-email")
    parser.add_argument("--send", action="store_true", help="Actually transmit via Resend (default is dry-run)")
    parser.add_argument("--dry-run", action="store_true", help="Render preview HTML to tmp_digest_preview.html without sending")
    parser.add_argument("--daily-cap", type=int, default=95, help="Max emails per run (Resend free cap=100/day)")
    parser.add_argument("--weekday-bucket", action="store_true", help="Stagger subscribers across 7 weekdays (id % 7)")
    args = parser.parse_args()

    digest_data = load_digest_data(Path(args.db), Path(args.public_dir), args.days_back, args.days_ahead)

    if args.test_email:
        jids = [x.strip() for x in (args.jurisdictions or "").split(",") if x.strip()]
        if not jids:
            jids = ["ocd-division/country:us/state:co/place:fort_collins"]
        subscribers = [
            {
                "email": args.test_email.strip(),
                "jurisdiction_ids": jids,
                "frequency": "weekly",
                "unsubscribe_token": "test-preview-token",
            }
        ]
    else:
        secret = os.getenv("CIVICPULSE_DIGEST_SECRET", "").strip()
        if not secret:
            raise SystemExit("Set CIVICPULSE_DIGEST_SECRET or pass --test-email for local testing.")
        subscribers = fetch_active_subscribers(args.site_url, secret)
        subscribers = filter_subscribers_for_daily_send(
            subscribers,
            daily_cap=args.daily_cap,
            weekday_bucket=args.weekday_bucket,
        )

    api_key = os.getenv("RESEND_API_KEY", "").strip()
    from_email = os.getenv("CIVICPULSE_FROM_EMAIL", "CivicPulse Alerts <onboarding@resend.dev>")

    sent = 0
    skipped = 0
    errors = 0

    for sub in subscribers:
        msg = render_subscriber_digest(sub, digest_data, site_url=args.site_url)
        if not msg:
            skipped += 1
            continue
        if args.send and not args.dry_run:
            if not api_key:
                raise SystemExit("Set RESEND_API_KEY environment variable to send emails.")
            res = send_via_resend(msg, api_key, from_email)
            if res["ok"]:
                sent += 1
            else:
                errors += 1
                print(f"[DIGEST][WARN] Failed for {msg['to']}: {res}")
        else:
            preview_path = Path("tmp_digest_preview.html")
            preview_path.write_text(msg["html"], encoding="utf-8")
            print(f"[DIGEST][DRY-RUN] Rendered '{msg['subject']}' for {msg['to']} -> {preview_path}")
            sent += 1

    print(
        "[EMAIL-DIGEST]",
        json.dumps(
            {
                "mode": "SEND" if (args.send and not args.dry_run) else "DRY_RUN",
                "subscribers": len(subscribers),
                "sent_or_previewed": sent,
                "skipped_no_updates": skipped,
                "errors": errors,
            }
        ),
    )


if __name__ == "__main__":
    main()
