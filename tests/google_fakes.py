"""Nakli Google (token server + Gmail profile), httpx.MockTransport se. Internet nahi."""

from __future__ import annotations

from urllib.parse import parse_qs

import httpx

from app.google.oauth import CALENDAR_READONLY, GMAIL_READONLY, GoogleOAuth

BOTH = f"{GMAIL_READONLY} {CALENDAR_READONLY}"


class FakeGoogle:
    def __init__(self, owner="owner@example.com"):
        self.owner = owner
        self.calls: list[tuple[str, dict]] = []
        self.revoked: list[str] = []
        self.refresh_count = 0
        self.refresh_error: str | None = None  # jaise "invalid_grant"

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
                    "access_token": f"at{self.refresh_count}", "expires_in": 3599, "scope": BOTH})
            code = form["code"]
            if code == "bad":
                return httpx.Response(400, json={"error": "invalid_grant"})
            scope = GMAIL_READONLY if code == "noscope" else BOTH
            access = "other-at" if code == "other" else "owner-at"
            body = {"access_token": access, "expires_in": 3599, "scope": scope}
            if code != "norefresh":
                body["refresh_token"] = f"rt-{code}"
            return httpx.Response(200, json=body)
        if url.startswith("https://gmail.googleapis.com/gmail/v1/users/me/profile"):
            auth = req.headers.get("authorization", "")
            email = "other@example.com" if auth == "Bearer other-at" else self.owner
            return httpx.Response(200, json={"emailAddress": email.upper()})
        return httpx.Response(404)

    def oauth(self, refresh_token: str = "", clock=None) -> tuple[GoogleOAuth, httpx.AsyncClient]:
        http = httpx.AsyncClient(transport=httpx.MockTransport(self.handler))
        kwargs = {"clock": clock} if clock else {}
        return GoogleOAuth(http, "cid.apps.googleusercontent.com", "csecret", refresh_token, **kwargs), http
