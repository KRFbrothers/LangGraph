"""Phase 5A: owner ke Gmail mein DRAFT banana. Bhejna (send) yahan hai hi nahi.

Simple shabdon mein:
- create_draft(to, subject, body) Gmail ke "Drafts" folder mein ek draft rakhta hai.
- Mail kisi ko jaata nahi. Tum Gmail kholkar khud dekhte ho aur khud Send dabate ho.
- Is class mein send ka koi function nahi hai, aur ye sirf .../drafts URL par jaati hai.
  (gmail.compose scope Google ke hisaab se send bhi allow karta hai, isliye rok code mein hai.)

Is PR (5A) mein ye class kahin judti nahi: na chat graph ka tool, na koi API.
Approve wala raasta (interrupt) Phase 5B mein aayega.

Nayi pip dependency nahi: MIME Python ki apni email library se, Google se baat httpx se.
"""

from __future__ import annotations

import base64
import re
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import getaddresses, parseaddr

import httpx

from app.google.oauth import GoogleAuthError, GoogleOAuth, insufficient_scope, post_with_retry

DRAFTS_URL = "https://gmail.googleapis.com/gmail/v1/users/me/drafts"
MAX_SUBJECT_CHARS = 200
MAX_BODY_CHARS = 5000
# Simple check: kuch@kuch.kuch, beech mein space ya <> nahi. Poora RFC nahi, jaan-boojhkar sakht.
_EMAIL_RE = re.compile(r"^[^@\s<>,;\"']+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")

WRITE_OFF = "Write band hai (GOOGLE_WRITE_ENABLED=false). Kuch nahi bana."
NO_SCOPE = (
    "Gmail draft ki permission nahi hai. Test page par dobara 'Google connect karo', "
    "chaaron box tick karo, aur naya token Cloud Run mein daalo."
)


class GmailWriteError(Exception):
    """User ko dikhane layak wajah, Hinglish mein."""


@dataclass
class DraftInput:
    """Python ke check kiye fields. Preview aur Google call dono yahi use karte hain."""

    to: str
    subject: str
    body: str


def check_draft(to: str, subject: str, body: str) -> DraftInput:
    """Draft ke fields check karo. Galat ho to GmailWriteError (saaf wajah ke saath).

    - To: sirf 1 email address. "Ravi <r@x.com>" bhi chalega, par draft mein sirf address jaata hai.
    - Subject: ek line (newline = header injection, band), max 200 akshar.
    - Body: plain text, max 5000 akshar.
    """
    to = (to or "").strip()
    if not to:
        raise GmailWriteError("To (kisko) wala email address chahiye.")
    if "\r" in to or "\n" in to:
        raise GmailWriteError("To mein newline nahi chal sakta.")
    if len(getaddresses([to])) != 1 or "," in to or ";" in to:
        raise GmailWriteError("Sirf 1 email address chalega (Phase 5 mein ek hi recipient).")
    _, addr = parseaddr(to)
    if not _EMAIL_RE.match(addr):
        raise GmailWriteError(f"Ye email address sahi nahi lagta: {addr or to}")

    subject = (subject or "").strip()
    if not subject:
        raise GmailWriteError("Subject chahiye.")
    if "\r" in subject or "\n" in subject:
        raise GmailWriteError("Subject ek hi line ka hona chahiye (newline nahi).")
    if len(subject) > MAX_SUBJECT_CHARS:
        raise GmailWriteError(f"Subject {MAX_SUBJECT_CHARS} akshar se lamba hai.")

    body = (body or "").strip()
    if not body:
        raise GmailWriteError("Mail ka text (body) chahiye.")
    if len(body) > MAX_BODY_CHARS:
        raise GmailWriteError(f"Mail ka text {MAX_BODY_CHARS} akshar se lamba hai.")
    return DraftInput(to=addr, subject=subject, body=body)


def build_raw(d: DraftInput) -> str:
    """Gmail ke liye MIME message, base64url mein. Sirf To, Subject aur plain text body.

    From header nahi daalte: Gmail khud owner ka address lagata hai.
    """
    msg = EmailMessage()
    msg["To"] = d.to
    msg["Subject"] = d.subject
    msg.set_content(d.body)  # text/plain, utf-8
    return base64.urlsafe_b64encode(msg.as_bytes()).decode("ascii")


class GmailWriter:
    """Sirf draft banata hai. Send, delete, update kuch nahi."""

    def __init__(self, http: httpx.AsyncClient, google: GoogleOAuth):
        self._http = http
        self._google = google

    async def create_draft(self, to: str, subject: str, body: str) -> str:
        """Draft banao, Gmail ka draft id lautao. Kuch bhi galat ho to GmailWriteError."""
        if not self._google.write_enabled:
            raise GmailWriteError(WRITE_OFF)
        d = check_draft(to, subject, body)
        try:
            r = await post_with_retry(
                self._http, self._google, DRAFTS_URL, json={"message": {"raw": build_raw(d)}}
            )
        except GoogleAuthError as exc:
            raise GmailWriteError(str(exc)) from exc
        except httpx.HTTPError as exc:
            # Pata nahi Google tak pahuncha ya nahi. Dobara try mat karo (2 draft ban sakte hain).
            raise GmailWriteError(
                "Gmail se jawab nahi aaya. Pakka nahi pata draft bana ya nahi: Gmail Drafts dekh lo."
            ) from exc
        if r.status_code == 200:
            draft_id = str((r.json() or {}).get("id", ""))
            if not draft_id:
                raise GmailWriteError("Gmail ne draft id nahi diya. Gmail Drafts dekh lo.")
            return draft_id
        if insufficient_scope(r):
            raise GmailWriteError(NO_SCOPE)
        text = r.text.lower()
        if r.status_code == 403 and ("has not been used" in text or "disabled" in text):
            raise GmailWriteError(
                "Gmail API on nahi hai. Google Cloud (OAuth wala project) > APIs & Services > "
                "Library > 'Gmail API' > Enable karo."
            )
        if r.status_code == 401:
            raise GmailWriteError(
                "Google ne token nahi maana. Test page par dobara 'Google connect karo'."
            )
        raise GmailWriteError(f"Gmail error ({r.status_code}). Draft nahi bana.")
