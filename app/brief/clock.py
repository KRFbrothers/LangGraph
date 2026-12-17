"""Brief ka "aaj" India ke time (Asia/Kolkata) se, server ke UTC se nahi.

Cloud Run UTC mein chalta hai. Subah 7 baje IST = raat 1:30 UTC, isliye
"aaj" hamesha BRIEF_TIMEZONE ke hisaab se nikalte hain.
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta, timezone, tzinfo
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

log = logging.getLogger(__name__)
IST = timezone(timedelta(hours=5, minutes=30), "IST")  # India mein DST nahi


def brief_tz(name: str) -> tzinfo:
    """Timezone ka naam (jaise Asia/Kolkata). Image mein tz data na ho to bhi IST chale."""
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        if name in {"Asia/Kolkata", "Asia/Calcutta", "IST"}:
            return IST
        log.warning("Timezone %r nahi mila, UTC use ho raha hai", name)
        return timezone.utc


def today_in(tz: tzinfo, now: datetime | None = None) -> date:
    return (now or datetime.now(timezone.utc)).astimezone(tz).date()
