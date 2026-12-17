"""Owner ke primary Google Calendar se aaj aur kal ke events (sirf padhna).

Sirf event ka naam aur time lete hain. Description, guests, location nahi.
Nayi pip dependency nahi: httpx se seedha Calendar REST API.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, tzinfo

import httpx

from app.google.oauth import GoogleAuthError, GoogleOAuth

EVENTS_URL = "https://www.googleapis.com/calendar/v3/calendars/primary/events"
MAX_EVENTS = 50


class CalendarError(Exception):
    """User ko dikhane layak wajah, Hinglish mein."""


@dataclass
class CalendarEvent:
    title: str
    day: date
    start: datetime | None  # None = poore din ka event
    end: datetime | None

    @property
    def all_day(self) -> bool:
        return self.start is None


def _parse(item: dict, tz: tzinfo) -> CalendarEvent | None:
    start, end = item.get("start") or {}, item.get("end") or {}
    title = (item.get("summary") or "(bina naam)").strip()
    if start.get("dateTime"):
        s = datetime.fromisoformat(start["dateTime"]).astimezone(tz)
        e = datetime.fromisoformat(end["dateTime"]).astimezone(tz) if end.get("dateTime") else s
        return CalendarEvent(title, s.date(), s, e)
    if start.get("date"):
        return CalendarEvent(title, date.fromisoformat(start["date"]), None, None)
    return None


def find_clashes(events: list[CalendarEvent]) -> list[tuple[CalendarEvent, CalendarEvent]]:
    """Time wale events jo ek doosre par chadh rahe hain (poore din wale nahi)."""
    timed = sorted((e for e in events if not e.all_day), key=lambda e: e.start)
    out = []
    for i, a in enumerate(timed):
        for b in timed[i + 1:]:
            if b.start >= a.end:
                break
            out.append((a, b))
    return out


class CalendarReader:
    def __init__(self, http: httpx.AsyncClient, google: GoogleOAuth):
        self._http = http
        self._google = google

    async def events(self, first_day: date, days: int, tz: tzinfo) -> list[CalendarEvent]:
        """first_day se `days` din tak ke events, tz (IST) ke hisaab se."""
        start = datetime.combine(first_day, time.min, tz)
        end = start + timedelta(days=days)
        try:
            token = await self._google.access_token()
        except GoogleAuthError as exc:
            raise CalendarError(str(exc)) from exc
        params = {
            "timeMin": start.isoformat(),
            "timeMax": end.isoformat(),
            "singleEvents": "true",  # repeat wale events alag-alag dikhen
            "orderBy": "startTime",
            "maxResults": MAX_EVENTS,
            "fields": "items(summary,start,end,status)",
        }
        try:
            r = await self._http.get(EVENTS_URL, params=params,
                                     headers={"Authorization": f"Bearer {token}"})
        except httpx.HTTPError as exc:
            raise CalendarError("Calendar tak pahunch nahi paaye. Thodi der baad try karo.") from exc
        if r.status_code != 200:
            text = r.text.lower()
            if r.status_code == 403 and ("has not been used" in text or "disabled" in text):
                raise CalendarError(
                    "Google Calendar API on nahi hai. Google Cloud (OAuth wala project) > "
                    "APIs & Services > Library > 'Google Calendar API' > Enable karo."
                )
            raise CalendarError(f"Calendar error ({r.status_code}). Thodi der baad try karo.")
        out = []
        for item in r.json().get("items") or []:
            if item.get("status") == "cancelled":
                continue
            ev = _parse(item, tz)
            if ev:
                out.append(ev)
        return out
