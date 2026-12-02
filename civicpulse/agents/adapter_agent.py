from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Literal, Optional, Tuple
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup
from pydantic import BaseModel, Field

from civicpulse.agents.local_runner import LLMCallable, RunnerConfig, run_structured_agent

HEADERS = {"User-Agent": "CivicPulse/2.0 (https://civics-d03.pages.dev)"}

VENDOR_SIGNATURES: Tuple[Tuple[str, re.Pattern[str]], ...] = (
    ("legistar", re.compile(r"https?://[a-z0-9.-]*legistar\.com", re.I)),
    ("civicclerk", re.compile(r"https?://[a-z0-9-]+\.portal\.civicclerk\.com", re.I)),
    ("primegov", re.compile(r"https?://[a-z0-9-]+\.primegov\.com", re.I)),
    ("diligent", re.compile(r"https?://[a-z0-9-]+\.community\.diligentoneplatform\.com", re.I)),
    ("boarddocs", re.compile(r"https?://(?:go\.)?boarddocs\.com/", re.I)),
    ("escribe", re.compile(r"https?://[a-z0-9.-]*escribemeetings\.com", re.I)),
    ("granicus", re.compile(r"https?://[a-z0-9.-]*granicus\.com", re.I)),
    ("civicplus", re.compile(r"/AgendaCenter\b", re.I)),
)


class AdapterProposalSchema(BaseModel):
    adapter_type: Literal[
        "legistar", "civicclerk", "primegov", "diligent",
        "boarddocs", "escribe", "granicus", "civicplus", "gov_web", "unknown"
    ]
    portal_url: str = Field(..., min_length=8)
    source_url: str = Field(..., min_length=8)
    evidence_quote: str = Field(..., min_length=4)
    confidence: Literal["high", "medium", "low"] = "medium"


@dataclass
class AdapterTriageResult:
    status: str  # "ok" | "dry_run" | "needs_review"
    jurisdiction_id: str
    detected_adapter: str = ""
    proposed_portal_url: str = ""
    detection_method: str = ""  # "deterministic" | "local_llm"
    proposal_path: str = ""
    model_used: str = ""
    error: str = ""


def fetch_page_html(url: str, timeout: int = 20) -> str:
    r = requests.get(url, headers=HEADERS, timeout=timeout, allow_redirects=True)
    r.raise_for_status()
    return r.text


def extract_candidate_links(html: str, base_url: str) -> List[Dict[str, str]]:
    """Extracts meeting/agenda/portal hyperlinks and iframe URLs from HTML."""
    soup = BeautifulSoup(html or "", "html.parser")
    seen: set[str] = set()
    links: List[Dict[str, str]] = []

    for tag in soup.find_all(["a", "iframe"]):
        raw = tag.get("href") if tag.name == "a" else tag.get("src")
        if not raw or raw.startswith(("javascript:", "mailto:", "tel:", "#")):
            continue
        full = urljoin(base_url, raw.strip())
        if full in seen:
            continue
        seen.add(full)
        text = " ".join((tag.get_text(" ") or "").split())[:100]
        if any(
            kw in f"{full} {text}".lower()
            for kw in ("agenda", "minute", "meeting", "council", "board", "legistar", "civicclerk", "primegov", "diligent", "boarddocs", "escribe", "granicus")
        ):
            links.append({"url": full, "text": text or tag.name})
    return links[:35]


def detect_vendor_deterministic(links: List[Dict[str, str]]) -> Optional[Tuple[str, str, str]]:
    """Returns (adapter_type, portal_url, evidence_text) if a known vendor URL is present."""
    for vendor, pat in VENDOR_SIGNATURES:
        for item in links:
            if pat.search(item["url"]):
                return vendor, item["url"], item.get("text") or item["url"]
    return None


def run_adapter_agent(
    *,
    jurisdiction_id: str,
    jurisdiction_name: str,
    landing_url: str,
    proposals_dir: Path = Path("proposals/adapters"),
    dry_run: bool = True,
    config: Optional[RunnerConfig] = None,
    llm_fn: Optional[LLMCallable] = None,
    html_fetch_fn: Callable[[str], str] = fetch_page_html,
) -> AdapterTriageResult:
    """Classifies a broken or missing portal feed and emits a human-reviewable adapter proposal."""
    try:
        html = html_fetch_fn(landing_url)
    except Exception as exc:
        return AdapterTriageResult(
            status="needs_review",
            jurisdiction_id=jurisdiction_id,
            error=f"Failed to fetch landing page {landing_url}: {exc}",
        )

    links = extract_candidate_links(html, landing_url)
    det = detect_vendor_deterministic(links)

    if det:
        adapter_type, portal_url, evidence = det
        method, model_used = "deterministic", "none"
    else:
        prompt = (
            "You are a civic data engineer classifying a municipal meeting portal vendor.\n"
            f"JURISDICTION: {jurisdiction_name} ({jurisdiction_id})\n"
            f"LANDING PAGE: {landing_url}\n"
            f"EXTRACTED LINKS JSON:\n{json.dumps(links, indent=2)}\n\n"
            "Classify the vendor (legistar, civicclerk, primegov, diligent, boarddocs, escribe, granicus, civicplus, gov_web, or unknown) "
            "and pick the primary public meetings portal_url from EXTRACTED LINKS.\n"
            "Return ONLY valid JSON with keys: adapter_type, portal_url, source_url, evidence_quote, confidence."
        )
        cfg = config or RunnerConfig.from_env()
        res = run_structured_agent(
            prompt,
            AdapterProposalSchema,
            config=cfg,
            max_retries=2,
            require_evidence=True,
            llm_fn=llm_fn,
        )
        if not res.ok or res.data is None:
            return AdapterTriageResult(
                status="needs_review",
                jurisdiction_id=jurisdiction_id,
                model_used=res.model,
                error="; ".join(res.errors[-2:]),
            )
        adapter_type = res.data.adapter_type
        portal_url = res.data.portal_url
        evidence = res.data.evidence_quote
        method, model_used = "local_llm", res.model

    slug = jurisdiction_id.split(":")[-1].strip().lower()
    out_file = proposals_dir / f"{slug}_adapter_proposal.json"
    proposal = {
        "jurisdiction_id": jurisdiction_id,
        "jurisdiction_name": jurisdiction_name,
        "landing_url": landing_url,
        "proposed_adapter_type": adapter_type,
        "proposed_portal_url": portal_url,
        "evidence": evidence,
        "detection_method": method,
        "requires_human_approval": True,
    }

    if dry_run:
        return AdapterTriageResult(
            status="dry_run",
            jurisdiction_id=jurisdiction_id,
            detected_adapter=adapter_type,
            proposed_portal_url=portal_url,
            detection_method=method,
            proposal_path=str(out_file),
            model_used=model_used,
        )

    out_file.parent.mkdir(parents=True, exist_ok=True)
    out_file.write_text(json.dumps(proposal, indent=2), encoding="utf-8")
    return AdapterTriageResult(
        status="ok",
        jurisdiction_id=jurisdiction_id,
        detected_adapter=adapter_type,
        proposed_portal_url=portal_url,
        detection_method=method,
        proposal_path=str(out_file),
        model_used=model_used,
    )


def make_adapter_job_handler(
    *,
    proposals_dir: Path = Path("proposals/adapters"),
    dry_run: bool = True,
    config: Optional[RunnerConfig] = None,
    llm_fn: Optional[LLMCallable] = None,
    html_fetch_fn: Callable[[str], str] = fetch_page_html,
):
    def _handler(job: Dict[str, Any]) -> Tuple[bool, Dict[str, Any], str]:
        payload = json.loads(job.get("payload_json") or "{}")
        landing = payload.get("landing_url") or payload.get("portal_url") or ""
        if not landing:
            return False, {"error": "Missing landing_url/portal_url in job payload"}, "none"
        r = run_adapter_agent(
            jurisdiction_id=job["jurisdiction_id"],
            jurisdiction_name=payload.get("jurisdiction_name") or job["jurisdiction_id"],
            landing_url=landing,
            proposals_dir=proposals_dir,
            dry_run=dry_run,
            config=config,
            llm_fn=llm_fn,
            html_fetch_fn=html_fetch_fn,
        )
        ok = r.status in ("ok", "dry_run")
        return ok, r.__dict__, r.model_used

    return _handler
