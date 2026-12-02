from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, Sequence, Tuple

from pydantic import BaseModel, Field

from civicpulse.agents.local_runner import LLMCallable, RunnerConfig, run_structured_agent


class BriefingItemSummary(BaseModel):
    title: str = Field(..., min_length=3)
    plain_summary: str = Field(..., min_length=5)
    what_changed: str = ""
    evidence_quote: str = ""


class AgendaBriefingBatch(BaseModel):
    items: List[BriefingItemSummary] = Field(default_factory=list)


@dataclass
class BriefingAgentResult:
    status: str  # "ok" | "needs_review"
    jurisdiction_id: str
    previews: List[Dict[str, Any]] = field(default_factory=list)
    lifecycles: List[Dict[str, Any]] = field(default_factory=list)
    model_used: str = ""
    error: str = ""


_BILL_CODE_RE = re.compile(
    r"\b(?:ordinance|resolution|bill|matter|file)\s*(?:no\.?|#)?\s*([A-Za-z0-9-]+(?:[-–][A-Za-z0-9]+)?)",
    re.IGNORECASE,
)


def extract_bill_identifier(title: str) -> str:
    m = _BILL_CODE_RE.search(title or "")
    return m.group(1).strip().upper() if m else ""


def compute_what_changed(prior_text: str, current_text: str) -> str:
    """Deterministic diff summary between an earlier draft/reading and a later revision."""
    p_clean = " ".join((prior_text or "").split())
    c_clean = " ".join((current_text or "").split())
    if not c_clean:
        return ""
    if not p_clean:
        return "Initial agenda / reading item published; no prior draft text on record."
    if p_clean.lower() == c_clean.lower():
        return "No material text changes detected since prior reading."

    ratio = SequenceMatcher(None, p_clean.lower()[:2000], c_clean.lower()[:2000]).ratio()
    p_sents = [s.strip() for s in re.split(r"(?<=[.!?])\s+", p_clean) if len(s.strip()) > 12]
    c_sents = [s.strip() for s in re.split(r"(?<=[.!?])\s+", c_clean) if len(s.strip()) > 12]
    p_set = {s.lower() for s in p_sents}
    added = [s for s in c_sents if s.lower() not in p_set][:2]

    pct_changed = round((1.0 - ratio) * 100)
    if added:
        return f"Revision (~{pct_changed}% text delta). Added/updated provisions: " + " | ".join(
            sn[:140] for sn in added
        )
    return f"Revision (~{pct_changed}% text delta) compared with prior reading."


def link_bill_lifecycles(events: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Groups related council items across meetings by ordinance/resolution ID or normalized title."""
    groups: Dict[str, List[Dict[str, Any]]] = {}
    for ev in events:
        title = str(ev.get("title") or "").strip()
        if not title:
            continue
        code = extract_bill_identifier(title)
        norm_title = re.sub(
            r"\b(?:first|second|1st|2nd)\s+reading\s*(?:of)?\b",
            "",
            title.lower(),
        )
        norm_title = re.sub(r"[^a-z0-9]+", " ", norm_title).strip()
        key = f"code:{code}" if code else f"title:{norm_title[:64]}"
        groups.setdefault(key, []).append(dict(ev))

    lifecycles: List[Dict[str, Any]] = []
    for key, items in groups.items():
        if len(items) < 2:
            continue
        ordered = sorted(items, key=lambda x: (str(x.get("meeting_date") or ""), str(x.get("event_id") or "")))
        lifecycles.append({
            "lifecycle_key": key,
            "title": ordered[-1].get("title") or ordered[0].get("title") or "",
            "stage_count": len(ordered),
            "stages": [
                {
                    "event_id": it.get("event_id", ""),
                    "meeting_date": it.get("meeting_date", ""),
                    "title": it.get("title", ""),
                    "outcome": it.get("outcome", ""),
                }
                for it in ordered
            ],
        })
    return lifecycles


def run_briefing_agent(
    *,
    jurisdiction_id: str,
    jurisdiction_name: str,
    upcoming_meetings: Sequence[Dict[str, Any]],
    historical_events: Sequence[Dict[str, Any]] = (),
    prior_reading_text: str = "",
    current_reading_text: str = "",
    portal_url: str = "",
    out_dir: Optional[Path] = None,
    dry_run: bool = True,
    config: Optional[RunnerConfig] = None,
    llm_fn: Optional[LLMCallable] = None,
) -> BriefingAgentResult:
    """Builds plain-English before-the-vote briefings, 1st->2nd reading diffs, and lifecycles."""
    cfg = config or RunnerConfig.from_env()
    model_used = cfg.model
    previews: List[Dict[str, Any]] = []

    for m in upcoming_meetings[:5]:
        m_title = str(m.get("meeting_title") or m.get("title") or "Upcoming Meeting").strip()
        m_date = str(m.get("meeting_date") or m.get("date") or "").strip()
        agenda_text = str(m.get("agenda_text") or "").strip()
        raw_items = m.get("items") or []

        item_summaries: List[Dict[str, Any]] = []
        if agenda_text:
            prompt = (
                "You are a neutral civic briefing writer summarizing upcoming municipal agenda items for residents.\n"
                "Summarize up to 3 substantive items in plain, non-partisan language. Do NOT invent facts.\n"
                "Return ONLY valid JSON matching key 'items' (list of objects with keys: "
                "title, plain_summary, what_changed, evidence_quote).\n\n"
                f"JURISDICTION: {jurisdiction_name}\n"
                f"MEETING: {m_title} ({m_date})\n"
                f"AGENDA TEXT:\n{agenda_text[:4500]}"
            )
            res = run_structured_agent(
                prompt,
                AgendaBriefingBatch,
                config=cfg,
                max_retries=2,
                require_evidence=False,
                llm_fn=llm_fn,
            )
            model_used = res.model or model_used
            if not res.ok or res.data is None:
                return BriefingAgentResult(
                    status="needs_review",
                    jurisdiction_id=jurisdiction_id,
                    model_used=model_used,
                    error="; ".join(res.errors[-2:]),
                )
            item_summaries = [x.model_dump() for x in res.data.items]
        else:
            for it in raw_items[:3]:
                it_title = str(it.get("title") if isinstance(it, dict) else it).strip()
                if it_title:
                    item_summaries.append({
                        "title": it_title,
                        "plain_summary": f"Scheduled agenda item: {it_title}.",
                        "what_changed": "",
                        "evidence_quote": "",
                    })

        diff_note = (
            compute_what_changed(prior_reading_text, current_reading_text)
            if (prior_reading_text or current_reading_text)
            else ""
        )
        previews.append({
            "jurisdiction_id": jurisdiction_id,
            "jurisdiction_name": jurisdiction_name,
            "meeting_date": m_date,
            "meeting_title": m_title,
            "portal_url": m.get("source_url") or portal_url,
            "what_changed": diff_note,
            "items": item_summaries,
            "how_to_engage": [
                "Review the full agenda packet on the official portal before the meeting.",
                "Check public-comment sign-up rules or written comment deadlines.",
                "Share your perspective with your district representative or full board.",
            ],
        })

    lifecycles = link_bill_lifecycles(historical_events)

    if not dry_run and out_dir is not None:
        out_dir.mkdir(parents=True, exist_ok=True)
        slug = jurisdiction_id.split(":")[-1].strip().lower()
        (out_dir / f"{slug}_briefing.json").write_text(
            json.dumps(
                {
                    "jurisdiction_id": jurisdiction_id,
                    "jurisdiction_name": jurisdiction_name,
                    "previews": previews,
                    "lifecycles": lifecycles,
                },
                indent=2,
            ),
            encoding="utf-8",
        )

    return BriefingAgentResult(
        status="ok",
        jurisdiction_id=jurisdiction_id,
        previews=previews,
        lifecycles=lifecycles,
        model_used=model_used,
    )


def make_briefing_job_handler(
    *,
    out_dir: Optional[Path] = Path("public/data/briefings"),
    dry_run: bool = False,
    config: Optional[RunnerConfig] = None,
    llm_fn: Optional[LLMCallable] = None,
):
    def _handler(job: Dict[str, Any]) -> Tuple[bool, Dict[str, Any], str]:
        payload = json.loads(job.get("payload_json") or "{}")
        r = run_briefing_agent(
            jurisdiction_id=job["jurisdiction_id"],
            jurisdiction_name=payload.get("jurisdiction_name") or job["jurisdiction_id"],
            upcoming_meetings=payload.get("upcoming_meetings") or [],
            historical_events=payload.get("historical_events") or [],
            prior_reading_text=payload.get("prior_reading_text") or "",
            current_reading_text=payload.get("current_reading_text") or "",
            portal_url=payload.get("portal_url") or "",
            out_dir=out_dir,
            dry_run=dry_run,
            config=config,
            llm_fn=llm_fn,
        )
        return r.status == "ok", r.__dict__, r.model_used

    return _handler
