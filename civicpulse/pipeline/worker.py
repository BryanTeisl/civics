from __future__ import annotations

import hashlib
import io
import json
import os
import re
import logging
logging.getLogger("pypdf").setLevel(logging.ERROR)
import threading
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import requests

from civicpulse.config import SETTINGS
from civicpulse.pipeline.progress_monitor import ProgressHeartbeat
from civicpulse.db import get_connection, init_db
from civicpulse.pipeline.metrics import compute_impact_score
from civicpulse.pipeline.validators import match_vote_to_active_roster

MAX_PDF_PAGES = 40
MAX_RAW_TEXT_CHARS = 50_000
LLM_PROMPT_CHARS = int(os.getenv("OLLAMA_PROMPT_CHARS", "8000"))
OLLAMA_MAX_CHUNKS = int(os.getenv("OLLAMA_MAX_CHUNKS", "3"))
OLLAMA_TIMEOUT = int(os.getenv("OLLAMA_TIMEOUT", "600"))
OLLAMA_NUM_CTX = int(os.getenv("OLLAMA_NUM_CTX", "4096"))
OLLAMA_NUM_PREDICT = int(os.getenv("OLLAMA_NUM_PREDICT", "2048"))
OLLAMA_HEARTBEAT_SEC = int(os.getenv("OLLAMA_HEARTBEAT_SEC", "30"))

CIVICCLERK_EVENT_RE = re.compile(
    r"https?://([a-z0-9-]+)\.portal\.civicclerk\.com/event/(\d+)",
    re.IGNORECASE,
)
PRIMEGOV_MEETING_RE = re.compile(
    r"(https?://[a-z0-9-]+\.primegov\.com)/Portal/Meeting\?.*?\bmeetingTemplateId=(\d+)",
    re.IGNORECASE,
)


def _format_duration(seconds: float) -> str:
    if seconds < 60:
        return f"{seconds:.1f}s"
    mins, rem = divmod(seconds, 60)
    return f"{int(mins)}m {rem:.1f}s"


def _start_heartbeat(
    doc_id: int,
    doc_start: float,
    interval: int = OLLAMA_HEARTBEAT_SEC,
) -> Tuple[threading.Event, Optional[threading.Thread]]:
    """Logs periodic elapsed-time updates while Ollama is running."""
    stop_event = threading.Event()
    if interval <= 0:
        return stop_event, None

    def _beat() -> None:
        while not stop_event.wait(interval):
            elapsed = _format_duration(time.perf_counter() - doc_start)
            print(f"[WORK]   ... doc_id={doc_id} still extracting ({elapsed} elapsed)", flush=True)

    thread = threading.Thread(target=_beat, daemon=True)
    thread.start()
    return stop_event, thread


def _extract_pdf_text(content: bytes, max_pages: int = MAX_PDF_PAGES) -> str:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(content))
    chunks: List[str] = []
    for page in reader.pages[:max_pages]:
        txt = (page.extract_text() or "").strip()
        if txt:
            chunks.append(txt)
    extracted = "\n\n".join(chunks)

    if len(extracted) < 120 and os.getenv("CIVICPULSE_ENABLE_VISION_FALLBACK", "1") != "0":
        try:
            from civicpulse.pipeline.pdf_vision import transcribe_scanned_pdf

            vision_text, backend = transcribe_scanned_pdf(content, max_pages=min(max_pages, 12))
            if len(vision_text) > len(extracted):
                print(f"[WORK][VISION] Recovered {len(vision_text):,} chars from scanned PDF via {backend}", flush=True)
                return vision_text
        except Exception:
            pass
    return extracted


def _extract_html_text(html: str) -> str:
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "nav", "footer", "noscript", "svg"]):
        tag.decompose()
    lines = [ln.strip() for ln in soup.get_text("\n").splitlines() if ln.strip()]
    return "\n".join(lines)


def _fetch_civicclerk_event_text(slug: str, event_id: str, preferred_doc_type: str) -> str:
    """Resolves a CivicClerk SPA event URL via the v1 API and fetches minutes/agenda text."""
    meta_url = f"https://{slug}.api.civicclerk.com/v1/Events/{event_id}"
    r = requests.get(meta_url, headers=SETTINGS.headers, timeout=SETTINGS.request_timeout)
    r.raise_for_status()
    data = r.json()
    files = data.get("publishedFiles") or []
    if not files:
        return ""

    def _file_rank(f: Dict[str, Any]) -> Tuple[int, int]:
        label = f"{f.get('type', '')} {f.get('name', '')}".lower()
        wants_minutes = preferred_doc_type == "minutes"
        if wants_minutes and "minute" in label:
            return (0, 0)
        if "minute" in label:
            return (1, 0)
        if "agenda" in label and "packet" not in label:
            return (2, 0)
        return (3, 0)

    chosen = sorted(files, key=_file_rank)[0]
    file_id = chosen.get("fileId") or chosen.get("id")
    if not file_id:
        return ""

    stream_url = (
        f"https://{slug}.api.civicclerk.com/v1/Meetings/"
        f"GetMeetingFileStream(fileId={file_id},plainText=true)"
    )
    fr = requests.get(stream_url, headers=SETTINGS.headers, timeout=max(30, SETTINGS.request_timeout))
    fr.raise_for_status()
    if fr.content[:5] == b"%PDF-" or "application/pdf" in fr.headers.get("Content-Type", "").lower():
        return _extract_pdf_text(fr.content)
    return fr.text.strip()


BROWSER_FALLBACK_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "application/pdf, text/html, application/xhtml+xml, */*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}


def _http_get_with_403_fallback(url: str, timeout: int) -> requests.Response:
    """Fetches a URL with default bot headers, retrying once with browser headers on HTTP 403."""
    resp = requests.get(
        url,
        headers=SETTINGS.headers,
        timeout=timeout,
        allow_redirects=True,
    )
    if getattr(resp, "status_code", None) == 403:
        from urllib.parse import urlparse

        parsed = urlparse(url)
        retry_headers = dict(BROWSER_FALLBACK_HEADERS)
        if parsed.scheme and parsed.netloc:
            retry_headers["Referer"] = f"{parsed.scheme}://{parsed.netloc}/"
        resp = requests.get(
            url,
            headers=retry_headers,
            timeout=timeout,
            allow_redirects=True,
        )
    return resp


def fetch_document_text(source_url: str, doc_type: str = "agenda") -> str:
    """Downloads a PDF, HTML page, or CivicClerk event stream and returns clean plain text."""
    url = (source_url or "").strip()
    if not url:
        return ""

    cc_match = CIVICCLERK_EVENT_RE.match(url)
    if cc_match:
        slug, event_id = cc_match.group(1), cc_match.group(2)
        text = _fetch_civicclerk_event_text(slug, event_id, doc_type)
        return text[:MAX_RAW_TEXT_CHARS]
    pg_match = PRIMEGOV_MEETING_RE.match(url)

    timeout = max(30, SETTINGS.request_timeout)
    if pg_match:
        base_url, template_id = pg_match.group(1), pg_match.group(2)
        compiled_url = f"{base_url}/Public/CompiledDocument/{template_id}"
        pg_resp = _http_get_with_403_fallback(compiled_url, timeout=timeout)
        pg_ctype = (pg_resp.headers.get("Content-Type") or "").lower()
        if pg_resp.ok and ("application/pdf" in pg_ctype or pg_resp.content[:5] == b"%PDF-"):
            return _extract_pdf_text(pg_resp.content)[:MAX_RAW_TEXT_CHARS]

    resp = _http_get_with_403_fallback(url, timeout=timeout)
    resp.raise_for_status()
    ctype = (resp.headers.get("Content-Type") or "").lower()

    if "application/pdf" in ctype or resp.content[:5] == b"%PDF-" or url.lower().endswith(".pdf"):
        text = _extract_pdf_text(resp.content)
    elif "text/plain" in ctype:
        text = resp.text.strip()
    else:
        text = _extract_html_text(resp.text)

    return text[:MAX_RAW_TEXT_CHARS]


def _match_entity_id(voter_name: str, entities: List[Dict[str, str]]) -> Optional[str]:
    """Delegates voter-name resolution to centralized active-roster FK validator."""
    return match_vote_to_active_roster(voter_name, entities)


def _is_pivotal_vote(vote_val: str, outcome: str, yes_count: int, no_count: int) -> int:
    v = (vote_val or "").strip().lower()
    passed = bool(re.match(r"^(passed|adopted|approved)", (outcome or "").strip(), re.IGNORECASE))
    if passed and v == "yes" and (yes_count - no_count) <= 2:
        return 1
    if not passed and v == "no" and (no_count - yes_count) <= 1:
        return 1
    return 0


def _normalize_vote_value(raw_vote: str) -> str | None:
    """
    Strictly maps raw vote strings to Yes, No, Abstain, or Absent.
    Returns None for empty/unrecognized tokens instead of falsely marking them Absent.
    Recusals map to 'Abstain' so UI filters (Yes/No/Abstain/Absent) display them.
    """
    val = " ".join((raw_vote or "").strip().lower().split())
    if not val:
        return None
    if val in {"yes", "aye", "yea", "for", "approve", "approved", "in favor"} or val.startswith(("yes ", "aye ")):
        return "Yes"
    if val in {"no", "nay", "against", "opposed"} or val.startswith(("no ", "nay ")):
        return "No"
    if any(tok in val for tok in ("abstain", "recus", "conflict", "not voting")):
        return "Abstain"
    if any(tok in val for tok in ("absent", "excused", "not present", "away")):
        return "Absent"
    return None


def _reconcile_vote_counts(
    stated: tuple[int, int, int, int],
    resolved_votes: list[dict],
    unmatched_count: int = 0,
    invalid_vote_count: int = 0,
) -> tuple[int, int, int, int, str, str]:
    """
    Reconciles stated (yes, no, abstain, absent) against matched individual votes.
    - Partial roll-call capture (recorded <= stated in every bucket) preserves stated counts
      and stays 'verified' with a partial_roll_call / unattributed note.
    - Over-count / contradiction (recorded > stated in any bucket) preserves stated counts
      and flags 'needs_review' with a tally_contradiction note.
    """
    s_yes, s_no, s_abs, s_miss = stated
    stated_total = s_yes + s_no + s_abs + s_miss

    r_yes = sum(1 for v in resolved_votes if v["vote_val"] == "Yes")
    r_no = sum(1 for v in resolved_votes if v["vote_val"] == "No")
    r_abs = sum(1 for v in resolved_votes if v["vote_val"] == "Abstain")
    r_miss = sum(1 for v in resolved_votes if v["vote_val"] == "Absent")

    notes: list[str] = []
    if unmatched_count:
        notes.append(f"unmatched_voters={unmatched_count}")
    if invalid_vote_count:
        notes.append(f"unrecognized_vote_values={invalid_vote_count}")

    # Case 1: Tally-only / voice vote
    if not resolved_votes:
        qa_status = "needs_review" if notes else "verified"
        return s_yes, s_no, s_abs, s_miss, qa_status, "; ".join(notes)

    # Case 2: LLM omitted header counts -> derive directly from individual votes
    if stated_total == 0:
        qa_status = "needs_review" if notes else "verified"
        return r_yes, r_no, r_abs, r_miss, qa_status, "; ".join(notes)

    # Case 3: Exact match
    if (s_yes, s_no, s_abs, s_miss) == (r_yes, r_no, r_abs, r_miss):
        qa_status = "needs_review" if notes else "verified"
        return s_yes, s_no, s_abs, s_miss, qa_status, "; ".join(notes)

    # Case 4: Partial roll-call capture (every recorded bucket <= stated bucket)
    if r_yes <= s_yes and r_no <= s_no and r_abs <= s_abs and r_miss <= s_miss:
        if r_yes == s_yes and r_no == s_no:
            if s_abs > r_abs:
                notes.append(f"unattributed_abstain={s_abs - r_abs}")
            if s_miss > r_miss:
                notes.append(f"unattributed_absent={s_miss - r_miss}")
        else:
            notes.append(
                f"partial_roll_call: stated={s_yes}-{s_no}-{s_abs}-{s_miss} vs recorded={r_yes}-{r_no}-{r_abs}-{r_miss}"
            )
        return s_yes, s_no, s_abs, s_miss, "verified", "; ".join(notes)

    # Case 5: True contradiction (recorded exceeds stated in at least one bucket)
    notes.append(
        f"tally_contradiction: stated={s_yes}-{s_no}-{s_abs}-{s_miss} vs recorded={r_yes}-{r_no}-{r_abs}-{r_miss}"
    )
    return s_yes, s_no, s_abs, s_miss, "needs_review", "; ".join(notes)





def _parse_ollama_events_json(raw_response: str) -> List[Dict[str, Any]]:
    """Parse Ollama JSON output; if truncated mid-stream, salvage all complete event objects."""
    text = (raw_response or "").strip()
    if not text:
        return []
    try:
        payload = json.loads(text)
        events = payload.get("events", []) if isinstance(payload, dict) else []
        return events if isinstance(events, list) else []
    except json.JSONDecodeError:
        pass

    m = re.search(r'"events"\s*:\s*\[', text)
    if not m:
        raise json.JSONDecodeError("No events array found in truncated response", text, 0)

    decoder = json.JSONDecoder()
    idx = m.end()
    salvaged: List[Dict[str, Any]] = []
    n = len(text)
    while idx < n:
        while idx < n and text[idx] in " \t\r\n,":
            idx += 1
        if idx >= n or text[idx] == "]":
            break
        try:
            obj, next_idx = decoder.raw_decode(text, idx)
            if isinstance(obj, dict) and obj.get("title"):
                salvaged.append(obj)
            idx = next_idx
        except json.JSONDecodeError:
            break

    if salvaged:
        return salvaged
    # Nothing complete could be salvaged; surface original JSONDecodeError
    json.loads(text)
    return []


_SECTION_BREAK_RE = re.compile(
    r"(?m)(?=^(?:ITEM\s+\d+|ORDINANCE\s+NO\.?|RESOLUTION\s+NO\.?|COUNCIL\s+BILL|PUBLIC\s+HEARING|CONSENT\s+(?:CALENDAR|AGENDA)|REGULAR\s+(?:AGENDA|BUSINESS)|NEW\s+BUSINESS|UNFINISHED\s+BUSINESS)\b)",
    re.IGNORECASE,
)


def chunk_meeting_text(
    raw_text: str,
    *,
    max_chars: int = LLM_PROMPT_CHARS,
    max_chunks: int = OLLAMA_MAX_CHUNKS,
) -> List[str]:
    """Splits long minutes into section/paragraph-aligned chunks instead of hard-truncating at 8k chars."""
    text = (raw_text or "").strip()
    if not text:
        return []
    if len(text) <= max_chars or max_chunks <= 1:
        return [text[:max_chars]]

    # First try splitting on legislative section headings, then paragraphs
    segments = [s.strip() for s in _SECTION_BREAK_RE.split(text) if s and s.strip()]
    if len(segments) <= 1:
        segments = [p.strip() for p in re.split(r"\n\s*\n", text) if p and p.strip()]
    if len(segments) <= 1:
        segments = [ln.strip() for ln in text.splitlines() if ln.strip()]

    chunks: List[str] = []
    buf: List[str] = []
    buf_len = 0

    for seg in segments:
        if len(seg) > max_chars:
            # Flush current buffer before slicing an oversized block
            if buf:
                chunks.append("\n\n".join(buf))
                buf, buf_len = [], 0
                if len(chunks) >= max_chunks:
                    break
            pos = 0
            while pos < len(seg) and len(chunks) < max_chunks:
                chunks.append(seg[pos : pos + max_chars].strip())
                pos += max_chars
            if len(chunks) >= max_chunks:
                break
            continue

        sep = 2 if buf else 0
        if buf_len + sep + len(seg) > max_chars:
            chunks.append("\n\n".join(buf))
            if len(chunks) >= max_chunks:
                buf, buf_len = [], 0
                break
            buf = [seg]
            buf_len = len(seg)
        else:
            buf.append(seg)
            buf_len += sep + len(seg)

    if buf and len(chunks) < max_chunks:
        chunks.append("\n\n".join(buf))

    return chunks or [text[:max_chars]]


def _extract_single_chunk(
    chunk_text: str,
    title: str,
    roster_hint: str,
    chunk_idx: int = 1,
    total_chunks: int = 1,
) -> List[Dict[str, Any]]:
    section_note = f" (Section {chunk_idx}/{total_chunks})" if total_chunks > 1 else ""
    prompt = (
        "You are a neutral, nonpartisan civic records extractor.\n"
        "Given the meeting document text below, extract ONLY formal legislative actions, ordinances, "
        "resolutions, budget votes, or motions actually present in the text. Do NOT invent items or votes.\n"
        "Return ONLY valid JSON with key 'events' containing a list of objects with keys:\n"
        "- title (string)\n"
        "- event_type ('ordinance'|'resolution'|'budget'|'motion'|'consent')\n"
        "- topic (short category e.g. 'Housing', 'Budget', 'Transit', 'Zoning', 'General')\n"
        "- outcome ('Passed'|'Failed'|'Tabled'|'Recorded')\n"
        "- yes_count (int), no_count (int), abstain_count (int), absent_count (int)\n"
        "- plain_summary (1-2 neutral plain-English sentences explaining what this does for residents)\n"
        "- diff_summary (brief note on what changed from prior policy, or empty string)\n"
        "- votes (optional list of objects with keys: name, vote ('Yes'|'No'|'Abstain'|'Absent'), "
        "rationale_summary, verbatim_quote)\n\n"
        "STRICT VOTE RULES:\n"
        "1. Include 'votes' ONLY when individual member votes, absences, or recusals appear in the text for that item.\n"
        "2. Explicitly include members marked Absent, Excused, Abstained, or Recused in 'votes' "
        "(map recused to 'Abstain' and note recusal in rationale_summary).\n"
        "3. Do NOT copy meeting-level roll call attendance into 'votes' if the item tally differs "
        "(e.g., 7 present at roll call but item passed 6-0).\n"
        "4. Never output more Yes/No/Abstain/Absent entries in 'votes' than the item's corresponding count.\n\n"
        "KEEP JSON COMPACT: omit empty rationale_summary, verbatim_quote, and diff_summary "
        "fields unless explicitly stated in the text.\n"
        f"KNOWN ROSTER: {roster_hint}\n"
        f"DOCUMENT TITLE: {title}{section_note}\n"
        f"TEXT:\n{chunk_text}"
    )
    resp = requests.post(
        SETTINGS.ollama_url,
        json={
            "model": SETTINGS.ollama_model,
            "prompt": prompt,
            "stream": False,
            "format": "json",
            "keep_alive": "15m",
            "options": {
                "temperature": 0.1,
                "num_ctx": OLLAMA_NUM_CTX,
                "num_predict": OLLAMA_NUM_PREDICT,
                "repeat_penalty": 1.1,
            },
        },
        timeout=OLLAMA_TIMEOUT,
    )
    resp.raise_for_status()
    return _parse_ollama_events_json(resp.json().get("response", "{}"))


_CANONICAL_EVENT_TYPES = frozenset({"ordinance", "resolution", "budget", "motion", "consent"})
_CANONICAL_OUTCOMES = {
    "passed": "Passed",
    "adopted": "Passed",
    "approved": "Passed",
    "carried": "Passed",
    "failed": "Failed",
    "denied": "Failed",
    "rejected": "Failed",
    "tabled": "Tabled",
    "continued": "Tabled",
    "postponed": "Tabled",
    "recorded": "Recorded",
}


def _normalize_extracted_event(ev: Dict[str, Any]) -> Dict[str, Any]:
    """Coerces freeform 3B LLM event_type / outcome strings into strict contract enums."""
    out = dict(ev)
    raw_type = str(out.get("event_type") or "").strip().lower()
    if raw_type not in _CANONICAL_EVENT_TYPES:
        blob = f"{raw_type} {out.get('title') or ''}".lower()
        if "ordinance" in blob:
            out["event_type"] = "ordinance"
        elif "resolution" in blob:
            out["event_type"] = "resolution"
        elif any(k in blob for k in ("budget", "appropriation", "mill levy")):
            out["event_type"] = "budget"
        elif "consent" in blob:
            out["event_type"] = "consent"
        else:
            out["event_type"] = "motion"

    raw_outcome = str(out.get("outcome") or "").strip().lower()
    out["outcome"] = _CANONICAL_OUTCOMES.get(raw_outcome, "Recorded")
    return out


def _call_ollama_extract(
    raw_text: str,
    title: str,
    roster_names: List[str],
) -> List[Dict[str, Any]]:
    roster_hint = ", ".join(roster_names) if roster_names else "Unknown"
    chunks = chunk_meeting_text(raw_text, max_chars=LLM_PROMPT_CHARS, max_chunks=OLLAMA_MAX_CHUNKS)
    if not chunks:
        return []

    combined: List[Dict[str, Any]] = []
    seen_keys: set[tuple[str, str]] = set()
    total = len(chunks)
    for idx, chunk in enumerate(chunks, start=1):
        events = _extract_single_chunk(chunk, title, roster_hint, chunk_idx=idx, total_chunks=total)
        for ev in events:
            if not isinstance(ev, dict):
                continue
            ev = _normalize_extracted_event(ev)
            t_key = re.sub(r"[^a-z0-9]+", " ", str(ev.get("title") or "").lower()).strip()
            o_key = str(ev.get("outcome") or "").strip().lower()
            dedupe_key = (t_key, o_key)
            if t_key and dedupe_key in seen_keys:
                continue
            if t_key:
                seen_keys.add(dedupe_key)
            combined.append(ev)
    return combined



def prioritize_pending_documents(
    docs: List[Any],
    *,
    limit: int,
    recent_days: int = 30,
    max_backfill_per_jur: Optional[int] = 2,
    today_iso: Optional[str] = None,
) -> List[Any]:
    """
    Orders pending documents so fresh meetings (last `recent_days`) always run first,
    while older historical backfill is interleaved fairly across jurisdictions with a
    per-jurisdiction cap (`max_backfill_per_jur`) so one town's backfill never starves others.
    """
    if not docs or limit <= 0:
        return []
    if max_backfill_per_jur is None or max_backfill_per_jur <= 0:
        return list(docs[:limit])

    from datetime import date, timedelta

    ref_date = date.fromisoformat(today_iso) if today_iso else datetime.now(timezone.utc).date()
    cutoff_iso = (ref_date - timedelta(days=recent_days)).isoformat()

    recent: List[Any] = []
    backfill_by_jur: Dict[str, List[Any]] = {}
    jur_order: List[str] = []

    for d in docs:
        mdate = str(d["meeting_date"] or "")[:10]
        if mdate and mdate >= cutoff_iso:
            recent.append(d)
        else:
            jid = str(d["jurisdiction_id"] or "")
            if jid not in backfill_by_jur:
                backfill_by_jur[jid] = []
                jur_order.append(jid)
            backfill_by_jur[jid].append(d)

    selected: List[Any] = list(recent[:limit])
    if len(selected) >= limit:
        return selected

    # Round-robin across jurisdictions up to max_backfill_per_jur each
    picked_per_jur: Dict[str, int] = {j: 0 for j in jur_order}
    overflow: List[Any] = []
    while len(selected) < limit:
        progressed = False
        for jid in jur_order:
            if len(selected) >= limit:
                break
            queue = backfill_by_jur[jid]
            if not queue:
                continue
            if picked_per_jur[jid] >= max_backfill_per_jur:
                continue
            selected.append(queue.pop(0))
            picked_per_jur[jid] += 1
            progressed = True
        if not progressed:
            break

    # If capacity remains (e.g. only 1 city has backfill), fill from overflow so GPU stays utilized
    if len(selected) < limit:
        for jid in jur_order:
            overflow.extend(backfill_by_jur[jid])
        selected.extend(overflow[: limit - len(selected)])

    return selected


def run_worker(
    db_path: Optional[str] = None,
    limit: int = 10,
    max_retries: int = 3,
    jurisdiction_id: Optional[str] = None,
    doc_type: Optional[str] = None,
    fetch_only: bool = False,
    requeue_skipped: bool = False,
    max_backfill_per_jur: Optional[int] = None,
) -> Dict[str, Any]:
    """Fetches missing document text (PDF/HTML/CivicClerk) and extracts structured votes via local Ollama."""
    init_db(db_path)
    conn = get_connection(db_path)
    stats: Dict[str, Any] = {
        "fetched": 0,
        "processed": 0,
        "events_created": 0,
        "votes_created": 0,
        "failed": 0,
        "skipped": 0,
    }
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    run_start = time.perf_counter()

    try:
        if requeue_skipped:
            conn.execute(
                "UPDATE documents SET status = 'pending', error_message = NULL WHERE status = 'skipped'"
            )
            conn.commit()

        where_clauses = ["status = 'pending'", "COALESCE(retry_count, 0) < ?"]
        params: List[Any] = [max_retries]
        if jurisdiction_id:
            where_clauses.append("jurisdiction_id = ?")
            params.append(jurisdiction_id)
        if doc_type:
            where_clauses.append("LOWER(doc_type) = ?")
            params.append(doc_type.lower())

        pool_limit = limit if jurisdiction_id else max(limit * 8, 120)
        params.append(pool_limit)

        # Prioritize minutes over agendas since minutes contain final roll-call tallies
        query = f"""
            SELECT * FROM documents
            WHERE {' AND '.join(where_clauses)}
            ORDER BY CASE WHEN LOWER(doc_type) = 'minutes' THEN 0 ELSE 1 END,
                     meeting_date DESC,
                     doc_id ASC
            LIMIT ?
        """
        raw_docs = conn.execute(query, params).fetchall()
        bf_cap = (
            max_backfill_per_jur
            if max_backfill_per_jur is not None
            else (None if jurisdiction_id else int(os.getenv("CIVICPULSE_MAX_BACKFILL_PER_JUR", "2")))
        )
        docs = prioritize_pending_documents(raw_docs, limit=limit, max_backfill_per_jur=bf_cap)
        total_docs = len(docs)
        if total_docs == 0:
            print("[WORK] No pending documents matched.", flush=True)

        roster_cache: Dict[str, List[Dict[str, str]]] = {}
        roster_autosynced: set[str] = set()

        for doc_idx, doc in enumerate(docs, start=1):
            doc_id = doc["doc_id"]
            div_id = doc["jurisdiction_id"]
            jur_short = div_id.split(":")[-1] if div_id else "unknown"
            raw_text = (doc["raw_text"] or "").strip()

            # Step 1: Fetch & cache raw_text if not already downloaded
            if not raw_text:
                print(
                    f"[WORK] [{doc_idx}/{total_docs}] Fetching doc_id={doc_id} "
                    f"({jur_short}, {doc['doc_type']})...",
                    flush=True,
                )
                try:
                    raw_text = fetch_document_text(doc["source_url"] or "", doc["doc_type"] or "agenda")
                    if raw_text:
                        conn.execute(
                            "UPDATE documents SET raw_text = ?, error_message = NULL WHERE doc_id = ?",
                            (raw_text, doc_id),
                        )
                        conn.commit()
                        stats["fetched"] += 1
                except Exception as exc:
                    retries = int(doc["retry_count"] or 0) + 1
                    new_status = "failed" if retries >= max_retries else "pending"
                    conn.execute(
                        "UPDATE documents SET status = ?, retry_count = ?, error_message = ? WHERE doc_id = ?",
                        (new_status, retries, f"Fetch error: {exc}"[:300], doc_id),
                    )
                    conn.commit()
                    stats["failed"] += 1
                    print(f"[WORK][WARN] doc_id={doc_id} fetch failed: {exc}", flush=True)
                    continue

            if len(raw_text) < 120:
                conn.execute(
                    "UPDATE documents SET status = ?, error_message = 'Insufficient text (<120 chars)', processed_at = ? WHERE doc_id = ?",
                    ('dead_letter' if (doc['doc_type'] or '').lower() == 'minutes' else 'skipped', now_iso, doc_id),
                )
                conn.commit()
                stats["skipped"] += 1
                print(
                    f"[WORK] [{doc_idx}/{total_docs}] Skipped doc_id={doc_id} (insufficient text: {len(raw_text)} chars)",
                    flush=True,
                )
                continue

            if fetch_only:
                print(
                    f"[WORK][FETCH] [{doc_idx}/{total_docs}] doc_id={doc_id} ({jur_short}, {doc['doc_type']}): "
                    f"cached {len(raw_text):,} chars",
                    flush=True,
                )
                continue

            # Step 2: Load jurisdiction roster once for roll-call matching
            if div_id not in roster_cache:
                rows = conn.execute(
                    "SELECT ocd_person_id, name FROM entities WHERE jurisdiction_id = ? AND active = 1",
                    (div_id,),
                ).fetchall()
                roster_cache[div_id] = [dict(r) for r in rows]
            if not roster_cache[div_id] and div_id not in roster_autosynced:
                roster_autosynced.add(div_id)
                print(
                    f"[WORK][ROSTER] No active roster for {jur_short}; auto-syncing before extraction...",
                    flush=True,
                )
                try:
                    from civicpulse.pipeline.roster_sync import sync_rosters

                    sync_rosters(db_path=db_path, jurisdiction_id=div_id, force=True)
                    rows = conn.execute(
                        "SELECT ocd_person_id, name FROM entities WHERE jurisdiction_id = ? AND active = 1",
                        (div_id,),
                    ).fetchall()
                    roster_cache[div_id] = [dict(r) for r in rows]
                    print(
                        f"[WORK][ROSTER] Loaded {len(roster_cache[div_id])} active official(s) for {jur_short}.",
                        flush=True,
                    )
                except Exception as exc:
                    print(
                        f"[WORK][ROSTER][WARN] Auto-sync failed for {jur_short}: {exc}",
                        flush=True,
                    )
            roster = roster_cache[div_id]

            # Step 3: Extract events & roll-call votes via local Ollama
            doc_start = time.perf_counter()
            doc_votes_added = 0
            prompt_chars = min(len(raw_text), LLM_PROMPT_CHARS)
            print(
                f"[WORK] [{doc_idx}/{total_docs}] Initiated doc_id={doc_id} "
                f"({jur_short}, {doc['meeting_date']}, {prompt_chars:,}/{len(raw_text):,} chars) "
                f"via {SETTINGS.ollama_model}...",
                flush=True,
            )
            stop_hb, hb_thread = _start_heartbeat(doc_id, doc_start)
            try:
                try:
                    extracted = _call_ollama_extract(
                        raw_text=raw_text,
                        title=doc["title"] or "",
                        roster_names=[r["name"] for r in roster],
                    )
                finally:
                    stop_hb.set()
                    if hb_thread:
                        hb_thread.join(timeout=1.0)

                for idx, ev in enumerate(extracted):
                    ev_title = (ev.get("title") or "").strip()
                    if not ev_title:
                        continue

                    ev_type = (ev.get("event_type") or "ordinance").strip().lower()
                    outcome = (ev.get("outcome") or "Recorded").strip()
                    plain_sum = (ev.get("plain_summary") or "").strip()
                    diff_sum = (ev.get("diff_summary") or "").strip()

                    # Resolve, normalize, and deduplicate individual votes BEFORE inserting event
                    resolved_votes: list[dict] = []
                    seen_person_ids: set[str] = set()
                    unmatched_count = 0
                    invalid_vote_count = 0

                    for v in ev.get("votes") or []:
                        person_id = _match_entity_id(v.get("name") or "", roster)
                        if not person_id:
                            unmatched_count += 1
                            continue
                        if person_id in seen_person_ids:
                            continue
                        raw_vote_str = (v.get("vote") or "").strip()
                        vote_val = _normalize_vote_value(raw_vote_str)
                        if not vote_val:
                            invalid_vote_count += 1
                            continue
                        seen_person_ids.add(person_id)
                        rationale = (v.get("rationale_summary") or "").strip()
                        if "recus" in raw_vote_str.lower() and "recus" not in rationale.lower():
                            rationale = f"Recused. {rationale}".strip()
                        resolved_votes.append(
                            {
                                "person_id": person_id,
                                "vote_val": vote_val,
                                "rationale_summary": rationale,
                                "verbatim_quote": (v.get("verbatim_quote") or "").strip(),
                            }
                        )

                    stated = (
                        int(ev.get("yes_count") or 0),
                        int(ev.get("no_count") or 0),
                        int(ev.get("abstain_count") or 0),
                        int(ev.get("absent_count") or 0),
                    )
                    yes_c, no_c, abs_c, miss_c, qa_status, qa_notes = _reconcile_vote_counts(
                        stated,
                        resolved_votes,
                        unmatched_count=unmatched_count,
                        invalid_vote_count=invalid_vote_count,
                    )

                    impact = compute_impact_score(ev_title, ev_type, yes_c, no_c, plain_sum)

                    ev_hash = hashlib.sha1(
                        f"{div_id}|{doc['meeting_date']}|{ev_title}|{idx}".encode("utf-8")
                    ).hexdigest()[:14]
                    event_id = f"ev_{ev_hash}"

                    ev_cols = {r[1] for r in conn.execute("PRAGMA table_info(events)").fetchall()}
                    if "qa_notes" in ev_cols:
                        cur = conn.execute(
                            """
                            INSERT OR IGNORE INTO events
                            (event_id, jurisdiction_id, doc_id, meeting_date, title, plain_summary, diff_summary,
                             qa_status, qa_notes, event_type, topic, outcome, yes_count, no_count, abstain_count,
                             absent_count, vote_margin, impact_score, source_url)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                event_id,
                                div_id,
                                doc_id,
                                doc["meeting_date"] or now_iso[:10],
                                ev_title,
                                plain_sum,
                                diff_sum,
                                qa_status,
                                qa_notes,
                                ev_type,
                                (ev.get("topic") or "General").strip(),
                                outcome,
                                yes_c,
                                no_c,
                                abs_c,
                                miss_c,
                                abs(yes_c - no_c),
                                impact,
                                doc["source_url"],
                            ),
                        )
                    else:
                        cur = conn.execute(
                            """
                            INSERT OR IGNORE INTO events
                            (event_id, jurisdiction_id, doc_id, meeting_date, title, plain_summary, diff_summary,
                             qa_status, event_type, topic, outcome, yes_count, no_count, abstain_count,
                             absent_count, vote_margin, impact_score, source_url)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                event_id,
                                div_id,
                                doc_id,
                                doc["meeting_date"] or now_iso[:10],
                                ev_title,
                                plain_sum,
                                diff_sum,
                                qa_status,
                                ev_type,
                                (ev.get("topic") or "General").strip(),
                                outcome,
                                yes_c,
                                no_c,
                                abs_c,
                                miss_c,
                                abs(yes_c - no_c),
                                impact,
                                doc["source_url"],
                            ),
                        )
                    if cur.rowcount > 0:
                        stats["events_created"] += 1

                    for rv in resolved_votes:
                        pivotal = _is_pivotal_vote(rv["vote_val"], outcome, yes_c, no_c)
                        vcur = conn.execute(
                            """
                            INSERT OR IGNORE INTO entity_actions
                            (event_id, entity_id, action_type, value, is_pivotal, rationale_summary, verbatim_quote, timestamp)
                            VALUES (?, ?, 'vote', ?, ?, ?, ?, ?)
                            """,
                            (
                                event_id,
                                rv["person_id"],
                                rv["vote_val"],
                                pivotal,
                                rv["rationale_summary"],
                                rv["verbatim_quote"],
                                now_iso,
                            ),
                        )
                        if vcur.rowcount > 0:
                            stats["votes_created"] += 1
                            doc_votes_added += 1

                conn.execute(
                    "UPDATE documents SET status = 'processed', processed_at = ?, error_message = NULL WHERE doc_id = ?",
                    (now_iso, doc_id),
                )
                conn.commit()
                stats["processed"] += 1
                doc_elapsed = _format_duration(time.perf_counter() - doc_start)
                print(
                    f"[WORK] [{doc_idx}/{total_docs}] Completed doc_id={doc_id} ({doc['meeting_date']}): "
                    f"extracted {len(extracted)} event(s), {doc_votes_added} vote(s) in {doc_elapsed}",
                    flush=True,
                )
            except Exception as exc:
                retries = int(doc["retry_count"] or 0) + 1
                new_status = "failed" if retries >= max_retries else "pending"
                conn.execute(
                    "UPDATE documents SET status = ?, retry_count = ?, error_message = ? WHERE doc_id = ?",
                    (new_status, retries, f"LLM error: {exc}"[:300], doc_id),
                )
                conn.commit()
                stats["failed"] += 1
                doc_elapsed = _format_duration(time.perf_counter() - doc_start)
                print(
                    f"[WORK][WARN] [{doc_idx}/{total_docs}] doc_id={doc_id} LLM extraction failed after {doc_elapsed}: {exc}",
                    flush=True,
                )

        total_elapsed = _format_duration(time.perf_counter() - run_start)
        stats["elapsed"] = total_elapsed
        print(f"[WORK] Total run time: {total_elapsed}", flush=True)
        return stats
    finally:
        conn.close()
