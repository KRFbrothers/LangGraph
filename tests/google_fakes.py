"""Nakli Google (token server, Gmail profile, Phase 5 write endpoints), httpx.MockTransport se.

Internet nahi."""

from __future__ import annotations

import json
from urllib.parse import parse_qs

import httpx

from app.google.oauth import (
    CALENDAR_EVENTS,
    CALENDAR_READONLY,
    GMAIL_COMPOSE,
    GMAIL_READONLY,
    GoogleOAuth,
)

BOTH = f"{GMAIL_READONLY} {CALENDAR_READONLY}"
ALL4 = f"{BOTH} {GMAIL_COMPOSE} {CALENDAR_EVENTS}"
DRAFTS = "https://gmail.googleapis.com/gmail/v1/users/me/drafts"
EVENTS = "https://www.googleapis.com/calendar/v3/calendars/primary/events"
INSUFFICIENT = {"error": {"code": 403, "message": "Request had insufficient authentication scopes.",
                          "errors": [{"reason": "insufficientPermissions"}],
                          "status": "PERMISSION_DENIED"}}


class FakeGoogle:
    def __init__(self, owner="owner@example.com"):
        self.owner = owner
        self.calls: list[tuple[str, dict]] = []
        self.revoked: list[str] = []
        self.refresh_count = 0
        self.refresh_error: str | None = None  # jaise "invalid_grant"
        self.refresh_scope = BOTH  # refresh par Google kaunse scopes batata hai
        # Phase 5 write: har POST (url, auth header, query, json body)
        self.writes: list[dict] = []
        self.write_fail: list[httpx.Response] = []  # aage ke write jawab (pehle ye, phir normal)
        self.event_ids: set[str] = set()  # calendar mein pehle se bane event ids

    def handler(self, req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        form = {k: v[0] for k, v in parse_qs(req.content.decode()).items()} if req.content else {}
        self.calls.append((url, form))
        if url.startswith("https://oauth2.googleapis.com/revoke"):
            self.revoked.append(form["token"])
            return httpx.Response(200)
        if url.startswith("https://oauth2.googleapis.com/token"):
            if form.get("client_secret") != "csecret":
                return httpx.Response(401, json={"error": "invalid_client"})
            if form["grant_type"] == "refresh_token":
                if self.refresh_error:
                    return httpx.Response(400, json={"error": self.refresh_error})
                self.refresh_count += 1
                return httpx.Response(200, json={
                    "access_token": f"at{self.refresh_count}", "expires_in": 3599,
                    "scope": self.refresh_scope})
            code = form["code"]
            if code == "bad":
                return httpx.Response(400, json={"error": "invalid_grant"})
            scope = {"noscope": GMAIL_READONLY, "write": ALL4}.get(code, BOTH)
            access = "other-at" if code == "other" else "owner-at"
            body = {"access_token": access, "expires_in": 3599, "scope": scope}
            if code != "norefresh":
                body["refresh_token"] = f"rt-{code}"
            return httpx.Response(200, json=body)
        if url.startswith("https://gmail.googleapis.com/gmail/v1/users/me/profile"):
            auth = req.headers.get("authorization", "")
            email = "other@example.com" if auth == "Bearer other-at" else self.owner
            return httpx.Response(200, json={"emailAddress": email.upper()})
        if url.startswith((DRAFTS, EVENTS)) or "/send" in url:
            return self._write(req)
        return httpx.Response(404)

    def _write(self, req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content) if req.content else None
        self.writes.append({"method": req.method, "url": str(req.url), "path": req.url.path,
                            "params": dict(req.url.params), "auth": req.headers.get("authorization"),
                            "json": body})
        if self.write_fail:
            return self.write_fail.pop(0)
        if req.url.path.endswith("/drafts"):
            return httpx.Response(200, json={"id": f"draft{len(self.writes)}", "message": {"id": "m1"}})
        if req.url.path.endswith("/events"):
            eid = (body or {}).get("id")
            if eid in self.event_ids:
                return httpx.Response(409, json={"error": {"code": 409, "message": "The requested identifier already exists.",
                                                           "errors": [{"reason": "duplicate"}]}})
            self.event_ids.add(eid)
            return httpx.Response(200, json={"id": eid, "status": "confirmed"})
        return httpx.Response(404)

    def oauth(self, refresh_token: str = "", clock=None,
              write_enabled: bool = False) -> tuple[GoogleOAuth, httpx.AsyncClient]:
        http = httpx.AsyncClient(transport=httpx.MockTransport(self.handler))
        kwargs = {"clock": clock} if clock else {}
        return GoogleOAuth(http, "cid.apps.googleusercontent.com", "csecret", refresh_token,
                           write_enabled=write_enabled, **kwargs), http
