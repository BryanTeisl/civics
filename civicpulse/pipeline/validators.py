from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Collection, Dict, List, Optional, Sequence, Tuple

# High-risk names frequently invented by small LLMs when a page is empty/JS-rendered.
# These are NOT hard-banned when grounded in source text or verified in allowlists;
# they trigger review flags or cluster quarantine instead.
HIGH_RISK_NAME_WATCHLIST = frozenset({
    "jane doe",
    "john doe",
    "john smith",
    "jane smith",
    "jane brown",
    "john brown",
    "mike green",
    "michael brown",
    "sarah white",
    "david black",
    "david green",
    "emily black",
    "karen johnson",
    "robert davis",
    "michael lee",
    "robert brown",
    "lisa white",
    "karen green",
    "michael green",
    "david lee",
    "emily johnson",
    "karen white",
    "linda clark",
    "robert green",
    "sarah davis",
})

BANNED_PROMPT_PLACEHOLDERS: Tuple[str, ...] = (
    "jane doe",
    "john doe",
    "john smith",
    "jane smith",
    "mayor john doe",
    "david green",
    "emily black",
)

_TITLE_PREFIX_RE = re.compile(
    r"^(?:Mayor\s+Pro\s+Tem|Mayor|Council\s*Member|Councilmember|Trustee|Commissioner|Director|Chair|Vice\s+Chair)\s+",
    re.IGNORECASE,
)
_ATTENDANCE_SUFFIX_RE = re.compile(
    r"\s*\((?:virtual|remote|zoom|online|absent|excused)\)\s*",
    re.IGNORECASE,
)
_HARD_SYNTHETIC_RE = re.compile(
    r"^(?:placeholder\b|test\s+user\b|sample\s+member\b|example\s+person\b|unknown\b|tbd\b|n/?a\b|vacant\b|seat\s+\d+\b)",
    re.IGNORECASE,
)


def clean_person_name(raw_name: str) -> str:
    """Strips role prefixes, (virtual) suffixes, and excess whitespace."""
    name = (raw_name or "").strip()
    name = _ATTENDANCE_SUFFIX_RE.sub(" ", name)
    name = _TITLE_PREFIX_RE.sub("", name)
    return re.sub(r"\s+", " ", name).strip()


def _norm_key(name: str) -> str:
    return re.sub(r"[^a-z\s]", "", clean_person_name(name).lower()).strip()



INSTITUTIONAL_NAME_RE = re.compile(
    r"\b("
    r"board of|city council|town council|town board|county commissioners|"
    r"board of education|school district|fire district|metro district|water district|special district|"
    r"planning commission|governing body|committee|commission|"
    r"department|division|agency|bureau|office of|city of|town of|county of|"
    r"public works|utilities|police|fire rescue|sheriff'?s?\s+office|"
    r"city manager|town manager|county manager|city attorney|town attorney|county attorney|"
    r"municipal|authority|administration|staff|clerk|"
    r"association|chamber of commerce|foundation|corporation|llc|inc\.?"
    r")\b",
    re.I,
)

NON_ELECTED_ROLE_RE = re.compile(
    r"\b("
    r"fire department|police department|department|division|agency|"
    r"city manager|town manager|county manager|city attorney|town attorney|county attorney|"
    r"city clerk|town clerk|county clerk|staff|superintendent|treasurer\s+office|"
    r"specialist|building\s+monitor|coordinator|administrative\s+assistant|executive\s+assistant|"
    r"secretary|analyst|administrator|principal|finance\s+director|communications\s+director|"
    r"human\s+resources|public\s+works\s+director|chief\s+of\s+police|fire\s+chief"
    r")\b",
    re.I,
)

_PLACEHOLDER_CONTACT_VALUES = frozenset({
    "not provided",
    "n/a",
    "na",
    "none",
    "null",
    "unknown",
    "tbd",
    "-",
    "--",
})
_PHONE_ONLY_RE = re.compile(r"^\+?\(?\d{3}\)?[\s.-]?\d{3}[\s.-]?\d{4}$")


def sanitize_contact_field(value: Optional[str], kind: str = "text") -> str:
    """Strips placeholder strings ('Not provided', 'N/A', etc.) from email/phone fields."""
    raw = (value or "").strip()
    if not raw or raw.lower() in _PLACEHOLDER_CONTACT_VALUES:
        return ""
    if kind == "email":
        return raw if ("@" in raw and "." in raw.split("@")[-1]) else ""
    if kind == "phone":
        digits = re.sub(r"\D", "", raw)
        return raw if len(digits) >= 7 else ""
    return raw


def clean_district(raw_district: Optional[str]) -> str:
    """Strips attendance suffixes like '(virtual)' and rejects raw phone numbers in district."""
    dist = _ATTENDANCE_SUFFIX_RE.sub(" ", (raw_district or "").strip())
    dist = re.sub(r"\s+", " ", dist).strip()
    if not dist or dist.lower() in _PLACEHOLDER_CONTACT_VALUES or _PHONE_ONLY_RE.match(dist):
        return "At-Large"
    return dist


def is_institutional_name(name: str) -> bool:
    """Returns True when an extracted string is a governing body or organization, not a person."""
    cleaned = clean_person_name(name)
    if not cleaned:
        return True
    return bool(INSTITUTIONAL_NAME_RE.search(cleaned))


def is_hard_synthetic_name(name: str) -> bool:
    """Returns True only for unambiguously non-human/placeholder tokens."""
    if is_institutional_name(name):
        return True
    raw = (name or "").strip()
    if not raw:
        return True
    if _HARD_SYNTHETIC_RE.match(raw):
        return True
    key = _norm_key(raw)
    return not key or bool(_HARD_SYNTHETIC_RE.match(key))


def is_high_risk_name(name: str) -> bool:
    """Returns True if the cleaned name is on the LLM filler watchlist."""
    return _norm_key(name) in HIGH_RISK_NAME_WATCHLIST


def is_grounded_in_text(name: str, source_text: str) -> bool:
    """Verifies the person's cleaned surname appears verbatim in source_text."""
    parts = _norm_key(name).split()
    if len(parts) < 2:
        return False
    surname = parts[-1]
    if len(surname) < 3:
        return False
    return bool(re.search(rf"\b{re.escape(surname)}\b", (source_text or "").lower()))


def validate_prompt_hygiene(prompt: str) -> None:
    """Raises ValueError if a prompt contains banned literal placeholder examples."""
    lower = (prompt or "").lower()
    found = [tok for tok in BANNED_PROMPT_PLACEHOLDERS if tok in lower]
    if found:
        raise ValueError(
            f"Prompt hygiene violation: banned placeholder token(s) detected: {', '.join(found)}"
        )


@dataclass
class SeatCountResult:
    ok: bool
    count: int
    min_seats: int
    max_seats: int
    reason: str = ""


def validate_seat_count(
    count: int,
    min_seats: int = 3,
    max_seats: int = 15,
    jurisdiction_id: Optional[str] = None,
    bounds_overrides: Optional[Dict[str, Tuple[int, int]]] = None,
) -> SeatCountResult:
    """Checks active roster size against per-jurisdiction sanity bounds."""
    if jurisdiction_id and bounds_overrides and jurisdiction_id in bounds_overrides:
        min_seats, max_seats = bounds_overrides[jurisdiction_id]
    if count < min_seats or count > max_seats:
        return SeatCountResult(
            ok=False,
            count=count,
            min_seats=min_seats,
            max_seats=max_seats,
            reason=f"Active seat count {count} outside allowed range [{min_seats}, {max_seats}]",
        )
    return SeatCountResult(ok=True, count=count, min_seats=min_seats, max_seats=max_seats)


def match_vote_to_active_roster(
    voter_name: str,
    active_entities: Sequence[Dict[str, Any]],
) -> Optional[str]:
    """
    Strictly matches an extracted voter name to an active entities row.
    Real sitting officials on the high-risk watchlist are NEVER blocked here
    because active_entities is already the verified foreign-key source of truth.
    """
    if is_hard_synthetic_name(voter_name):
        return None
    target = _norm_key(voter_name)
    if not target:
        return None

    eligible = [
        ent for ent in active_entities
        if ent.get("active", 1) in (1, True) and ent.get("ocd_person_id")
    ]
    for ent in eligible:
        if _norm_key(ent.get("name", "")) == target:
            return str(ent["ocd_person_id"])

    target_last = target.split()[-1]
    if len(target_last) < 3:
        return None
    surname_hits = [
        str(ent["ocd_person_id"])
        for ent in eligible
        if _norm_key(ent.get("name", "")).split()[-1:] == [target_last]
    ]
    return surname_hits[0] if len(surname_hits) == 1 else None


@dataclass
class VoteValidationReport:
    matched: List[Dict[str, Any]] = field(default_factory=list)
    rejected: List[Dict[str, Any]] = field(default_factory=list)


def validate_vote_records(
    votes: Sequence[Dict[str, Any]],
    active_entities: Sequence[Dict[str, Any]],
) -> VoteValidationReport:
    """Partitions extracted votes into active-FK matched votes and rejected items."""
    report = VoteValidationReport()
    for item in votes:
        raw_name = str(item.get("name") or "")
        if is_hard_synthetic_name(raw_name):
            report.rejected.append({**item, "reject_reason": "hard_synthetic_name"})
            continue
        entity_id = match_vote_to_active_roster(raw_name, active_entities)
        if not entity_id:
            report.rejected.append({**item, "reject_reason": "unknown_or_inactive_entity"})
            continue
        report.matched.append({**item, "entity_id": entity_id, "clean_name": clean_person_name(raw_name)})
    return report


@dataclass
class RosterValidationReport:
    ok: bool
    needs_review: bool = False
    accepted: List[Dict[str, Any]] = field(default_factory=list)
    flagged_for_review: List[Dict[str, Any]] = field(default_factory=list)
    rejected: List[Dict[str, Any]] = field(default_factory=list)
    seat_check: Optional[SeatCountResult] = None
    review_reasons: List[str] = field(default_factory=list)


def validate_roster_batch(
    members: Sequence[Dict[str, Any]],
    source_text: Optional[str] = None,
    min_seats: int = 3,
    max_seats: int = 15,
    jurisdiction_id: Optional[str] = None,
    bounds_overrides: Optional[Dict[str, Tuple[int, int]]] = None,
    verified_allowlist: Optional[Collection[str]] = None,
    cluster_quarantine_threshold: int = 2,
) -> RosterValidationReport:
    """
    Cleans, deduplicates, grounds, and bounds-checks an extracted roster.
    - Hard-rejects non-human placeholders, incomplete names, duplicates, and ungrounded names.
    - Allows grounded high-risk names (e.g., a real councilmember named Michael Brown)
      while flagging them for a lightweight audit check.
    - Quarantines the batch (ok=False, needs_review=True) if an unverified high-risk
      name appears without source_text OR if >= cluster_quarantine_threshold unverified
      high-risk names appear together.
    """
    allow_keys = {_norm_key(n) for n in (verified_allowlist or ())}
    accepted: List[Dict[str, Any]] = []
    flagged_for_review: List[Dict[str, Any]] = []
    rejected: List[Dict[str, Any]] = []
    review_reasons: List[str] = []
    seen: set[str] = set()
    unverified_watchlist_hits = 0

    for member in members:
        raw_name = str(member.get("name") or "")
        cleaned = clean_person_name(raw_name)
        key = _norm_key(cleaned)

        raw_role = str(member.get("role") or "")
        if is_hard_synthetic_name(raw_name) or len(key.split()) < 2:
            rejected.append({**member, "reject_reason": "hard_synthetic_or_incomplete_name"})
            continue
        if raw_role and NON_ELECTED_ROLE_RE.search(raw_role):
            rejected.append({**member, "reject_reason": "non_elected_role"})
            continue
        if key in seen:
            rejected.append({**member, "reject_reason": "duplicate_name"})
            continue

        is_verified = key in allow_keys
        grounded = True if source_text is None else is_grounded_in_text(cleaned, source_text)

        if not is_verified and not grounded:
            rejected.append({**member, "reject_reason": "not_grounded_in_source_text"})
            continue

        seen.add(key)
        raw_dist = str(member.get("district") or "").strip()
        clean_phone = sanitize_contact_field(member.get("phone"), kind="phone")
        if not clean_phone and _PHONE_ONLY_RE.match(raw_dist):
            clean_phone = sanitize_contact_field(raw_dist, kind="phone")
        entry = {
            **member,
            "name": cleaned,
            "district": clean_district(raw_dist),
            "email": sanitize_contact_field(member.get("email"), kind="email"),
            "phone": clean_phone,
        }

        if not is_verified and is_high_risk_name(cleaned):
            unverified_watchlist_hits += 1
            if source_text is None:
                flagged_for_review.append({**entry, "review_reason": "high_risk_name_without_source_text"})
                continue
            flagged_for_review.append({**entry, "review_reason": "high_risk_name_grounded_spotcheck"})

        accepted.append(entry)

    needs_review = False
    if any(f["review_reason"] == "high_risk_name_without_source_text" for f in flagged_for_review):
        needs_review = True
        review_reasons.append("Unverified high-risk name(s) present without source_text grounding")

    if unverified_watchlist_hits >= cluster_quarantine_threshold:
        needs_review = True
        review_reasons.append(
            f"High-risk name cluster detected ({unverified_watchlist_hits} unverified watchlist hits)"
        )

    mayor_count = sum(
        1
        for m in accepted
        if re.search(r"\bmayor\b", str(m.get("role") or ""), re.I)
        and not re.search(r"pro\s*tem|vice|deputy|assistant", str(m.get("role") or ""), re.I)
    )
    if mayor_count > 1:
        needs_review = True
        review_reasons.append(
            f"Multiple active Mayors extracted ({mayor_count}); expected at most 1 per council"
        )

    seat_check = validate_seat_count(
        len(accepted),
        min_seats=min_seats,
        max_seats=max_seats,
        jurisdiction_id=jurisdiction_id,
        bounds_overrides=bounds_overrides,
    )
    if not seat_check.ok:
        review_reasons.append(seat_check.reason)

    return RosterValidationReport(
        ok=seat_check.ok and len(accepted) > 0 and not needs_review,
        needs_review=needs_review,
        accepted=accepted,
        flagged_for_review=flagged_for_review,
        rejected=rejected,
        seat_check=seat_check,
        review_reasons=review_reasons,
    )
