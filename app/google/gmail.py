"""Owner ke Gmail se pichhle 24 ghante ke unread mails (sirf padhna).

Morning brief ke liye bas itna chahiye: kisne bheja aur subject kya hai.
MORNING_BRIEF_EMAIL_MODE tay karta hai kitna data aage (Gemini tak) jaaye:
- none    = Gmail ko call hi nahi karte
- subject = sender ka naam + subject
- snippet = upar ke saath mail ki pehli ek-do line (Gmail ka "snippet")

Pura mail body kabhi nahi mangte, aur kuch bhi DB mein save nahi hota.

Phase 3 (PR C): follow-ups. Jo mail tumne bheja aur N din (default 3) se
uska jawab nahi aaya. Sirf thread ki "metadata" padhte hain (kisko, subject,
kab), body nahi. Iske liye bhi gmail.readonly kaafi hai.
Nayi pip dependency nahi: httpx se seedha Gmail REST API.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import getaddresses, parseaddr
from typing import Literal

import httpx

from app.google.oauth import GoogleAuthError, GoogleOAuth

API = "https://gmail.googleapis.com/gmail/v1/users/me"
# Inbox ke unread, 1 din ke andar. Promotions/Social tab wale bahar (sirf shor).
QUERY = "is:unread in:inbox newer_than:1d -category:promotions -category:social"
SNIPPET_CHARS = 160
PARALLEL = 5  # ek saath max kitni Gmail requests
FOLLOWUP_WINDOW_DAYS = 14  # isse purane bheje mails follow-up mein nahi dekhte
FOLLOWUP_SCAN = 30  # max kitne bheje mails dekhte hain (har thread = 1 Gmail call)
# Inko jawab ki ummeed nahi hoti (no-reply wale pate).
NO_REPLY_HINTS = ("noreply", "no-reply", "donotreply", "do-not-reply", "mailer-daemon")

EmailMode = Literal["none", "subject", "snippet"]


class GmailError(Exception):
    """User ko dikhane layak wajah, Hinglish mein."""


@dataclass
class MailItem:
    sender: str  # naam (naam na ho to email)
    subject: str
    snippet: str | None = None  # sirf snippet mode mein


@dataclass
class FollowUp:
    to: str  # pehle recipient ka naam (naam na ho to email)
    subject: str
    days: int  # kitne din se jawab nahi


def sender_name(from_header: str) -> str:
    """'Ravi Kumar <ravi@x.com>' -> 'Ravi Kumar'. Naam na ho to email."""
    name, addr = parseaddr(from_header or "")
    return (name or addr or "(pata nahi)").strip()


def _headers(msg: dict) -> dict[str, str]:
    out = {}
    for h in (msg.get("payload") or {}).get("headers") or []:
        name = str(h.get("name", "")).lower()
        if name in {"from", "to", "subject"} and name not in out:
            out[name] = str(h.get("value", ""))
    return out


def _error(r: httpx.Response) -> GmailError:
    try:
        err = r.json().get("error") or {}
    except ValueError:
        err = {}
    text = str(err.get("message", "") if isinstance(err, dict) else "").lower()
    if r.status_code == 403 and ("has not been used" in text or "disabled" in text):
        return GmailError(
            "Gmail API on nahi hai. Google Cloud (OAuth wala project) > APIs & Services > "
            "Library > 'Gmail API' > Enable karo."
        )
    if r.status_code in (401, 403):
        return GmailError("Gmail ne permission nahi di. Test page par 'Google check karo' dabao.")
    return GmailError(f"Gmail error ({r.status_code}). Thodi der baad try karo.")


class GmailReader:
    def __init__(self, http: httpx.AsyncClient, google: GoogleOAuth):
        self._http = http
        self._google = google

    async def _get(self, url: str, params) -> dict:
        try:
            token = await self._google.access_token()
        except GoogleAuthError as exc:
            raise GmailError(str(exc)) from exc
        try:
            r = await self._http.get(url, params=params, headers={"Authorization": f"Bearer {token}"})
        except httpx.HTTPError as exc:
            raise GmailError("Gmail tak pahunch nahi paaye. Thodi der baad try karo.") from exc
        if r.status_code != 200:
            raise _error(r)
        return r.json()

    async def recent_unread(self, mode: EmailMode, max_results: int = 20) -> list[MailItem]:
        """Naye se purane ki taraf. mode=none par Gmail ko call hi nahi."""
        if mode == "none":
            return []
        listing = await self._get(f"{API}/messages", {"q": QUERY, "maxResults": max_results})
        ids = [m["id"] for m in listing.get("messages") or [] if m.get("id")][:max_results]
        sem = asyncio.Semaphore(PARALLEL)

        async def one(msg_id: str) -> MailItem:
            async with sem:
                msg = await self._get(
                    f"{API}/messages/{msg_id}",
                    [("format", "metadata"), ("metadataHeaders", "From"),
                     ("metadataHeaders", "Subject")],
                )
            h = _headers(msg)
            snippet = None
            if mode == "snippet":
                snippet = " ".join(str(msg.get("snippet", "")).split())[:SNIPPET_CHARS] or None
            return MailItem(
                sender=sender_name(h.get("from", "")),
                subject=(h.get("subject") or "(bina subject)").strip(),
                snippet=snippet,
            )

        return list(await asyncio.gather(*(one(i) for i in ids)))

    async def awaiting_reply(
        self, days: int = 3, max_items: int = 8, now: datetime | None = None
    ) -> list[FollowUp]:
        """Tumhare bheje mails jinka `days` din se jawab nahi aaya. Sabse purane pehle.

        Tarika: pichhle 14 din ke bheje mails ke threads dekho. Thread ka aakhri
        mail (draft chhod kar) tumhara hi ho, aur `days` din se purana ho, to
        matlab samne wale ne jawab nahi diya.
        """
        if days <= 0 or max_items <= 0:
            return []
        now = now or datetime.now(timezone.utc)
        query = f"in:sent newer_than:{FOLLOWUP_WINDOW_DAYS}d older_than:{days}d"
        listing = await self._get(f"{API}/messages", {"q": query, "maxResults": FOLLOWUP_SCAN})
        thread_ids: list[str] = []
        for m in listing.get("messages") or []:
            tid = m.get("threadId")
            if tid and tid not in thread_ids:
                thread_ids.append(tid)
        sem = asyncio.Semaphore(PARALLEL)

        async def one(tid: str) -> FollowUp | None:
            async with sem:
                thread = await self._get(
                    f"{API}/threads/{tid}",
                    [("format", "metadata"), ("metadataHeaders", "From"),
                     ("metadataHeaders", "To"), ("metadataHeaders", "Subject")],
                )
            return _followup(thread, days, now)

        found = [f for f in await asyncio.gather(*(one(t) for t in thread_ids)) if f]
        found.sort(key=lambda f: f.days, reverse=True)
        return found[:max_items]


def _followup(thread: dict, days: int, now: datetime) -> FollowUp | None:
    """Thread ka aakhri asli mail tumhara hai aur `days` din purana? To follow-up."""
    msgs = [m for m in thread.get("messages") or [] if "DRAFT" not in (m.get("labelIds") or [])]
    if not msgs:
        return None
    last = max(msgs, key=lambda m: int(m.get("internalDate") or 0))
    if "SENT" not in (last.get("labelIds") or []):
        return None  # aakhri mail kisi aur ka = jawab aa chuka
    try:
        sent_at = datetime.fromtimestamp(int(last["internalDate"]) / 1000, timezone.utc)
    except (KeyError, ValueError, TypeError):
        return None
    waited = (now - sent_at).days
    if waited < days:
        return None
    h = _headers(last)
    _, me = parseaddr(h.get("from", ""))
    others = [(n, a) for n, a in getaddresses([h.get("to", "")]) if a and a.lower() != me.lower()]
    if not others:
        return None  # khud ko bheja mail
    name, addr = others[0]
    if any(hint in addr.lower() for hint in NO_REPLY_HINTS):
        return None
    return FollowUp(
        to=(name or addr).strip(),
        subject=(h.get("subject") or "(bina subject)").strip(),
        days=waited,
    )
