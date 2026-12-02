from __future__ import annotations

from datetime import date
from typing import Any, Dict, List, Optional, Sequence


def filter_subscribers_for_daily_send(
    subscribers: Sequence[Dict[str, Any]],
    *,
    daily_cap: int = 95,
    weekday_bucket: bool = False,
    today: Optional[date] = None,
) -> List[Dict[str, Any]]:
    """
    Filters active subscribers for Resend Free (100 emails/day cap):
      - When weekday_bucket=True, partitions subscribers across 7 days using `id % 7`.
      - Hard-caps the returned batch at `daily_cap` (default 95).
    """
    active = [s for s in subscribers if s.get("active", 1) in (1, True)]
    if weekday_bucket:
        target_day = (today or date.today()).weekday()
        active = [
            s for idx, s in enumerate(active)
            if int(s.get("id", idx)) % 7 == target_day
        ]
    return active[: max(0, int(daily_cap))]
