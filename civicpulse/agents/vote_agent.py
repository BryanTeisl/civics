from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Dict, List, Literal, Optional, Sequence, Tuple

from pydantic import BaseModel, Field

from civicpulse.agents.local_runner import LLMCallable, RunnerConfig, run_structured_agent
from civicpulse.pipeline.validators import validate_vote_records

MIN_PARSEABLE_CHARS = 200
SEGMENT_TRIGGER_CHARS = 12_000
MAX_SEGMENT_CHARS = 4_500

_HOUSEKEEPING_RE = re.compile(
    r"^\s*(?:call\s+to\s+order|pledge\s+of\s+allegiance|invocation|roll\s+call|"
    r"approval\s+of\s+(?:the\s+)?agenda|approval\s+of\s+(?:prior\s+)?minutes|"
    r"public\s+comment\s+guidelines|council\s+reports|announcements|adjourn(?:ment)?)\b",
    re.IGNORECASE,
)

_ITEM_HEADER_RE = re.compile(
    r"(?m)^(?=(?:Item\s+\d+[A-Z]?\.?|Ordinance\s+No\.?\s*[\w-]+|Resolution\s+No\.?\s*[\w-]+|"
    r"Action\s+Item\s+\d+|\d+\.\s+(?:Ordinance|Resolution|Public\s+Hearing|Budget|Zoning|Motion)))",
    re.IGNORECASE,
)


class ExtractedVoteItem(BaseModel):
    name: str
    vote: Literal["Yes", "No", "Abstain", "Absent"]
    rationale_summary: str = ""
    verbatim_quote: str = ""


class ExtractedActionItem(BaseModel):
    title: str = Field(..., min_length=3)
    event_type: Literal["ordinance", "resolution", "budget", "motion", "consent"] = "ordinance"
    topic: str = "General"
    outcome: Literal["Passed", "Failed", "Tabled", "Recorded"] = "Recorded"
    yes_count: int = Field(default=0, ge=0)
    no_count: int = Field(default=0, ge=0)
    abstain_count: int = Field(default=0, ge=0)
    absent_count: int = Field(default=0, ge=0)
    plain_summary: str = ""
    evidence_quote: str = Field(..., min_length=5)
    votes: List[ExtractedVoteItem] = Field(default_factory=list)


class SegmentExtractionBatch(BaseModel):
    events: List[ExtractedActionItem] = Field(default_factory=list)


@dataclass
class VoteAgentResult:
    status: str  # "ok" | "dead_letter" | "needs_review"
    events: List[Dict[str, Any]]
    rejected_votes: List[Dict[str, Any]]
    segments_processed: int
    model_used: str = ""
    error: str = ""


def segment_meeting_text(raw_text: str, max_segment_chars: int = MAX_SEGMENT_CHARS) -> List[str]:
    """
    Pass 1 (Deterministic Segmenter):
    Splits minutes into substantive agenda-item chunks, drops routine housekeeping
    sections, and bounds each chunk to `max_segment_chars` so small local LLMs
    never truncate JSON mid-stream.
    """
    text = (raw_text or "").strip()
    if len(text) < MIN_PARSEABLE_CHARS:
        return []

    parts = [p.strip() for p in _ITEM_HEADER_RE.split(text) if p and p.strip()]
    if not parts:
        parts = [text]

    substantive: List[str] = []
    for part in parts:
        first_line = part.splitlines()[0].strip() if part.splitlines() else ""
        if _HOUSEKEEPING_RE.match(first_line) and len(part) < 1200:
            continue
        # Sub-chunk oversized single sections cleanly on paragraph/line boundaries
        if len(part) <= max_segment_chars:
            substantive.append(part)
        else:
            start = 0
            while start < len(part):
                end = min(len(part), start + max_segment_chars)
                if end < len(part):
                    nl = part.rfind("\n", start + int(max_segment_chars * 0.6), end)
                    if nl > start:
                        end = nl
                chunk = part[start:end].strip()
                if chunk:
                    substantive.append(chunk)
                start = end
    return substantive


def _build_segment_prompt(segment_text: str, doc_title: str, active_roster_names: Sequence[str]) -> str:
    roster_line = ", ".join(active_roster_names) if active_roster_names else "Not provided"
    return (
        "You are a neutral, nonpartisan civic records extractor.\n"
        "Extract ONLY formal legislative actions (ordinances, resolutions, budgets, zoning, or motions) "
        "present in the TEXT below. Do NOT invent items, tallies, or member names.\n"
        "For individual roll-call votes, use ONLY names from ACTIVE ROSTER.\n"
        "Every extracted event MUST include a verbatim `evidence_quote` copied from TEXT.\n"
        "Return ONLY valid JSON matching key 'events' (list of objects with keys: "
        "title, event_type, topic, outcome, yes_count, no_count, abstain_count, absent_count, "
        "plain_summary, evidence_quote, votes[{name, vote, rationale_summary, verbatim_quote}]).\n\n"
        f"ACTIVE ROSTER: {roster_line}\n"
        f"DOCUMENT TITLE: {doc_title}\n"
        f"TEXT:\n{segment_text}"
    )


def run_vote_agent(
    *,
    raw_text: str,
    doc_title: str,
    active_entities: Sequence[Dict[str, Any]],
    config: Optional[RunnerConfig] = None,
    llm_fn: Optional[LLMCallable] = None,
) -> VoteAgentResult:
    """
    Two-pass sub-document vote extractor:
      - Routes scanned/OCR-empty PDFs (<200 chars) straight to status='dead_letter'.
      - Segments long documents and runs constrained JSON extraction per chunk.
      - Validates all extracted votes against active_entities foreign keys.
    """
    text = (raw_text or "").strip()
    if len(text) < MIN_PARSEABLE_CHARS:
        return VoteAgentResult(
            status="dead_letter",
            events=[],
            rejected_votes=[],
            segments_processed=0,
            error=f"Unparseable or scanned/OCR-only document ({len(text)} chars < {MIN_PARSEABLE_CHARS})",
        )

    segments = (
        segment_meeting_text(text)
        if len(text) > SEGMENT_TRIGGER_CHARS or _ITEM_HEADER_RE.search(text)
        else [text[:MAX_SEGMENT_CHARS]]
    )
    if not segments:
        return VoteAgentResult(
            status="ok",
            events=[],
            rejected_votes=[],
            segments_processed=0,
        )

    roster_names = [
        str(e["name"]) for e in active_entities if e.get("active", 1) in (1, True) and e.get("name")
    ]
    cfg = config or RunnerConfig.from_env()
    all_events: List[Dict[str, Any]] = []
    all_rejected: List[Dict[str, Any]] = []
    model_used = cfg.model

    for seg in segments:
        prompt = _build_segment_prompt(seg, doc_title, roster_names)
        run_res = run_structured_agent(
            prompt,
            SegmentExtractionBatch,
            config=cfg,
            max_retries=2,
            require_evidence=True,
            llm_fn=llm_fn,
        )
        model_used = run_res.model or model_used
        if not run_res.ok or run_res.data is None:
            return VoteAgentResult(
                status="needs_review",
                events=all_events,
                rejected_votes=all_rejected,
                segments_processed=len(segments),
                model_used=model_used,
                error="; ".join(run_res.errors[-2:]),
            )

        for ev in run_res.data.events:
            vote_dicts = [v.model_dump() for v in ev.votes]
            vrep = validate_vote_records(vote_dicts, active_entities)
            all_rejected.extend(vrep.rejected)

            ev_dict = ev.model_dump()
            ev_dict["votes"] = vrep.matched
            ev_dict["source_segment"] = seg
            all_events.append(ev_dict)

    return VoteAgentResult(
        status="ok",
        events=all_events,
        rejected_votes=all_rejected,
        segments_processed=len(segments),
        model_used=model_used,
    )


def make_vote_job_handler(
    *,
    config: Optional[RunnerConfig] = None,
    llm_fn: Optional[LLMCallable] = None,
):
    """Returns a JobHandler compatible with civicpulse.agents.job_queue.run_orchestrator."""

    def _handler(job: Dict[str, Any]) -> Tuple[bool, Dict[str, Any], str]:
        import json

        payload = json.loads(job.get("payload_json") or "{}")
        res = run_vote_agent(
            raw_text=payload.get("raw_text", ""),
            doc_title=payload.get("title", ""),
            active_entities=payload.get("active_entities", []),
            config=config,
            llm_fn=llm_fn,
        )
        if res.status == "dead_letter":
            raise RuntimeError(f"DEAD_LETTER: {res.error}")
        if res.status != "ok":
            return False, {"error": res.error, "status": res.status}, res.model_used
        return (
            True,
            {
                "events": res.events,
                "rejected_votes": res.rejected_votes,
                "segments_processed": res.segments_processed,
                "roster_size": len(payload.get("active_entities", [])),
            },
            res.model_used,
        )

    return _handler
