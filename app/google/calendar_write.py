"""Phase 5A: owner ke primary Google Calendar mein EVENT banana. Bas itna.

Simple shabdon mein:
- create_event(...) tumhare apne calendar mein ek event daalta hai.
- Guests (attendees) kabhi nahi jaate, aur sendUpdates=none. Kisi ko invite mail nahi jaata.
- Delete ya update ka koi function nahi hai.
- Time hamesha IST (Asia/Kolkata) mein.
- Event id hum khud dete hain (Phase 5B mein action_id). Wahi id dobara bheji to
  Google 409 "duplicate" deta hai. Iska matlab "pehle ban chuka", to hum use success
  maante hain. Isse server restart ke baad dobara chalne par bhi 2 event nahi bante.

Is PR (5A) mein ye class kahin judti nahi: na chat graph ka tool, na koi API.

Nayi pip dependency nahi: httpx se seedha Calendar REST API.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, tzinfo
import httpx

# Fixed +05:30 (India mein DST nahi). ZoneInfo nahi, kyunki slim image mein tz data na ho to crash.
from app.brief.clock import IST
from app.google.oauth import GoogleAuthError, GoogleOAuth, insufficient_scope, post_with_retry

EVENTS_URL = "https://www.googleapis.com/calendar/v3/calendars/primary/events"
IST_NAME = "Asia/Kolkata"
MIN_MINUTES = 5
MAX_MINUTES = 480  # 8 ghante
MAX_TITLE_CHARS = 200
MAX_DESCRIPTION_CHARS = 2000
# Google ka rule: base32hex akshar (a-v aur 0-9), 5 se 1024 lamba.
_EVENT_ID_RE = re.compile(r"^[a-v0-9]{5,1024}$")

WRITE_OFF = "Write band hai (GOOGLE_WRITE_ENABLED=false). Kuch nahi bana."
NO_SCOPE = (
    "Calendar event ki permission nahi hai. Test page par dobara 'Google connect karo', "
    "chaaron box tick karo, aur naya token Cloud Run mein daalo."
)


class CalendarWriteError(Exception):
    """User ko dikhane layak wajah, Hinglish mein."""


@dataclass
class EventInput:
    """Python ke check kiye fields. Preview aur Google call dono yahi use karte hain."""

    event_id: str
    title: str
    start: datetime  # hamesha IST, timezone ke saath
    minutes: int
    description: str = ""

    @property
    def end(self) -> datetime:
        return self.start + timedelta(minutes=self.minutes)


@dataclass
class CreatedEvent:
    event_id: str
    already_existed: bool = False  # True = 409 duplicate, pehle hi ban chuka tha


def check_event(
    event_id: str,
    title: str,
    start: datetime,
    minutes: int,
    description: str = "",
    tz: tzinfo = IST,
) -> EventInput:
    """Event ke fields check karo. Galat ho to CalendarWriteError.

    start bina timezone ke ho to IST maana jaata hai. Timezone ke saath ho to IST mein badalta hai.
    """
    event_id = (event_id or "").strip()
    if not _EVENT_ID_RE.match(event_id):
        raise CalendarWriteError("Event id galat hai (sirf a-v aur 0-9, 5 se 1024 akshar).")
    title = (title or "").strip()
    if not title:
        raise CalendarWriteError("Event ka naam (title) chahiye.")
    if "\r" in title or "\n" in title:
        raise CalendarWriteError("Event ka naam ek hi line ka hona chahiye.")
    if len(title) > MAX_TITLE_CHARS:
        raise CalendarWriteError(f"Event ka naam {MAX_TITLE_CHARS} akshar se lamba hai.")
    if not isinstance(start, datetime):
        raise CalendarWriteError("Event ka time (date aur time) chahiye.")
    start = start.replace(tzinfo=tz) if start.tzinfo is None else start.astimezone(tz)
    if isinstance(minutes, bool) or not isinstance(minutes, int):
        raise CalendarWriteError("Duration minute mein (poori ginti) chahiye.")
    if not MIN_MINUTES <= minutes <= MAX_MINUTES:
        raise CalendarWriteError(f"Duration {MIN_MINUTES} se {MAX_MINUTES} minute ke beech honi chahiye.")
    description = (description or "").strip()
    if len(description) > MAX_DESCRIPTION_CHARS:
        raise CalendarWriteError(f"Description {MAX_DESCRIPTION_CHARS} akshar se lambi hai.")
    return EventInput(event_id, title, start, minutes, description)


def build_body(e: EventInput) -> dict:
    """Google ko jaane wala event. attendees field kabhi nahi hota."""
    body = {
        "id": e.event_id,
        "summary": e.title,
        "start": {"dateTime": e.start.isoformat(), "timeZone": IST_NAME},
        "end": {"dateTime": e.end.isoformat(), "timeZone": IST_NAME},
    }
    if e.description:
        body["description"] = e.description
    return body


class CalendarWriter:
    """Sirf apne primary calendar mein event banata hai. Delete, update, guests kuch nahi."""

    def __init__(self, http: httpx.AsyncClient, google: GoogleOAuth):
        self._http = http
        self._google = google

    async def create_event(
        self,
        event_id: str,
        title: str,
        start: datetime,
        minutes: int,
        description: str = "",
    ) -> CreatedEvent:
        if not self._google.write_enabled:
            raise CalendarWriteError(WRITE_OFF)
        e = check_event(event_id, title, start, minutes, description)
        try:
            r = await post_with_retry(
                self._http, self._google, EVENTS_URL,
                json=build_body(e), params={"sendUpdates": "none"},
            )
        except GoogleAuthError as exc:
            raise CalendarWriteError(str(exc)) from exc
        except httpx.HTTPError as exc:
            raise CalendarWriteError(
                "Calendar se jawab nahi aaya. Pakka nahi pata event bana ya nahi: calendar dekh lo."
            ) from exc
        if r.status_code == 200:
            return CreatedEvent(event_id=str((r.json() or {}).get("id") or e.event_id))
        if r.status_code == 409:
            # Same id wala event pehle se hai = pichhli koshish mein ban chuka tha.
            return CreatedEvent(event_id=e.event_id, already_existed=True)
        if insufficient_scope(r):
            raise CalendarWriteError(NO_SCOPE)
        text = r.text.lower()
        if r.status_code == 403 and ("has not been used" in text or "disabled" in text):
            raise CalendarWriteError(
                "Google Calendar API on nahi hai. Google Cloud (OAuth wala project) > "
                "APIs & Services > Library > 'Google Calendar API' > Enable karo."
            )
        if r.status_code == 401:
            raise CalendarWriteError(
                "Google ne token nahi maana. Test page par dobara 'Google connect karo'."
            )
        raise CalendarWriteError(f"Calendar error ({r.status_code}). Event nahi bana.")
