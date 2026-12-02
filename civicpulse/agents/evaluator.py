from __future__ import annotations

import re
from typing import Any, Dict, List, Tuple


def _norm_ws(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip().lower())


def evaluate_vote_extraction(job: Dict[str, Any], result_data: Dict[str, Any]) -> Tuple[bool, str]:
    """
    Deterministic Evaluation Agent for `agent_jobs` (0% LLM load).
    Verifies:
      1. Every extracted event has a verbatim `evidence_quote` grounded in its source segment.
      2. Vote tallies are internally consistent with individual roll-call votes and roster size.
      3. Outcome string aligns with yes_count vs no_count when a formal tally is recorded.
    """
    events: List[Dict[str, Any]] = result_data.get("events") or []
    roster_size: int = int(result_data.get("roster_size") or 0)
    failures: List[str] = []

    for idx, ev in enumerate(events):
        title = ev.get("title") or f"event[{idx}]"
        quote = (ev.get("evidence_quote") or "").strip()
        seg = ev.get("source_segment") or ""

        # 1. Verbatim evidence grounding
        if not quote or (seg and _norm_ws(quote) not in _norm_ws(seg)):
            failures.append(f"{title}: evidence_quote not found verbatim in source text")

        # 2. Tally math vs roster bounds & recorded roll-call actions
        yes_c = int(ev.get("yes_count") or 0)
        no_c = int(ev.get("no_count") or 0)
        abs_c = int(ev.get("abstain_count") or 0)
        miss_c = int(ev.get("absent_count") or 0)
        total_tally = yes_c + no_c + abs_c + miss_c

        if roster_size > 0 and total_tally > roster_size:
            failures.append(f"{title}: tally total ({total_tally}) exceeds active roster size ({roster_size})")

        votes = ev.get("votes") or []
        if votes and total_tally > 0:
            rec_yes = sum(1 for v in votes if v.get("vote") == "Yes")
            rec_no = sum(1 for v in votes if v.get("vote") == "No")
            if rec_yes > yes_c or rec_no > no_c:
                failures.append(
                    f"{title}: individual roll-call votes ({rec_yes}Y/{rec_no}N) exceed summary tally ({yes_c}Y/{no_c}N)"
                )

        # 3. Outcome vs tally direction sanity
        outcome = (ev.get("outcome") or "").lower()
        if outcome == "passed" and no_c > yes_c and (yes_c + no_c) > 0:
            failures.append(f"{title}: outcome='Passed' contradicts tally ({yes_c}-{no_c})")
        if outcome == "failed" and yes_c > no_c and (yes_c + no_c) > 0:
            failures.append(f"{title}: outcome='Failed' contradicts tally ({yes_c}-{no_c})")

        # 4. Any non-empty verbatim_quote on an individual vote must also ground in source text
        for v in votes:
            vq = (v.get("verbatim_quote") or "").strip()
            if vq and seg and _norm_ws(vq) not in _norm_ws(seg):
                failures.append(f"{title}: vote quote for {v.get('name')} not grounded in source text")

    if failures:
        return False, " | ".join(failures[:4])
    return True, f"Verified {len(events)} event(s)"
