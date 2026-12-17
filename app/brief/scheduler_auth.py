"""Check karo ki request sach mein Cloud Scheduler se aayi hai.

Cloud Scheduler har request ke saath Google ka signed token (OIDC) bhejta hai:
"Authorization: Bearer <token>". Token mein likha hota hai ki kis service
account ne bheja (email) aur kis URL ke liye (audience). Hum teen cheezein
check karte hain:
1. Token Google ne sign kiya hai (Google ki public keys se)
2. email == BRIEF_SCHEDULER_SA (tumhara Scheduler wala service account)
3. audience == hamara job URL

Koi password ya secret Scheduler mein nahi rakhna padta.
Nayi dependency nahi: google-auth pehle se hai.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable

log = logging.getLogger(__name__)


def _google_verify(token: str, audiences: list[str]) -> dict:
    """Google ki keys se token check (network call, isliye thread mein chalta hai)."""
    from google.auth.transport.requests import Request
    from google.oauth2 import id_token

    return id_token.verify_oauth2_token(token, Request(), audience=audiences)


class SchedulerAuth:
    def __init__(self, service_account: str, verify: Callable[[str, list[str]], dict] = _google_verify):
        self.service_account = service_account.strip().lower()
        self._verify = verify

    async def ok(self, token: str, audiences: list[str]) -> bool:
        if not self.service_account or not token:
            return False
        try:
            claims = await asyncio.to_thread(self._verify, token, audiences)
        except Exception:  # noqa: BLE001 - galat/expired token = bas mana
            log.warning("Scheduler token check fail")
            return False
        email = str(claims.get("email", "")).lower()
        if email != self.service_account or claims.get("email_verified") not in (True, "true"):
            log.warning("Scheduler token kisi aur service account ka hai")
            return False
        return True
