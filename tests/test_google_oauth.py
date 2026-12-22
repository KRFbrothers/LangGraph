"""GoogleOAuth helper ke tests: nakli Google, asli network nahi."""

from urllib.parse import parse_qs, urlparse

import jwt
import pytest

from app.google.oauth import (
    CALENDAR_EVENTS,
    CALENDAR_READONLY,
    GMAIL_COMPOSE,
    GMAIL_READONLY,
    GoogleAuthError,
    check_state,
    make_state,
    missing_scopes,
    scopes_for,
)
from app.main import GOOGLE_OFF_NO_CONFIG, _setup_google
from tests.google_fakes import ALL4, FakeGoogle

SECRET = "test-secret-test-secret-test-secret"


def test_auth_url_is_read_only_and_offline():
    fake = FakeGoogle()
    google, _ = fake.oauth()
    url = urlparse(google.auth_url("https://x.run.app/v1/google/callback", "st"))
    q = {k: v[0] for k, v in parse_qs(url.query).items()}
    assert url.netloc == "accounts.google.com"
    assert set(q["scope"].split()) == {GMAIL_READONLY, CALENDAR_READONLY}  # sirf padhna
    assert q["access_type"] == "offline" and q["prompt"] == "consent"
    assert q["redirect_uri"] == "https://x.run.app/v1/google/callback" and q["state"] == "st"


def test_state_roundtrip_and_rejects():
    check_state(make_state(SECRET), SECRET)
    with pytest.raises(GoogleAuthError, match="state nahi"):
        check_state(None, SECRET)
    with pytest.raises(GoogleAuthError, match="test page se shuru nahi"):
        check_state(make_state("doosra-secret-doosra-secret-doosra-xx"), SECRET)
    # Login wala JWT (purpose nahi) state ki tarah nahi chalega
    login_like = jwt.encode({"sub": "owner@example.com"}, SECRET, "HS256")
    with pytest.raises(GoogleAuthError, match="test page se shuru nahi"):
        check_state(login_like, SECRET)
    expired = jwt.encode({"purpose": "google_connect", "exp": 1}, SECRET, "HS256")
    with pytest.raises(GoogleAuthError, match="10 minute"):
        check_state(expired, SECRET)


def test_state_is_not_a_login_token(settings):
    """State ka JWT kabhi owner login ki tarah kaam na kare."""
    from app.auth.owner import AuthError, verify_jwt

    with pytest.raises(AuthError):
        verify_jwt(make_state(settings.jwt_secret.get_secret_value()), settings)


def test_missing_scopes():
    assert missing_scopes({GMAIL_READONLY, CALENDAR_READONLY, "openid"}) == []
    assert missing_scopes({GMAIL_READONLY}) == [CALENDAR_READONLY]
    # Phase 5: flag on wali list mein write scopes bhi
    both = {GMAIL_READONLY, CALENDAR_READONLY}
    assert missing_scopes(both, scopes_for(True)) == [GMAIL_COMPOSE, CALENDAR_EVENTS]
    assert missing_scopes(both, scopes_for(False)) == []


def test_write_flag_default_off(settings):
    """Default mein write band: setting false, GoogleOAuth read-only, auth URL mein 2 scopes."""
    assert settings.google_write_enabled is False
    assert settings.write_approval_ttl_minutes == 15
    google, _ = FakeGoogle().oauth()
    assert google.write_enabled is False and google.required_scopes == [GMAIL_READONLY, CALENDAR_READONLY]
    assert google.has_write_scopes is False


async def test_has_write_scopes_needs_flag_and_token():
    fake = FakeGoogle()
    fake.refresh_scope = ALL4
    off, http = fake.oauth("rt-saved")
    await off.access_token()
    assert off.has_write_scopes is False  # token mein hain, par flag off
    on, _ = fake.oauth("rt-saved", write_enabled=True)
    assert on.has_write_scopes is False  # abhi token liya hi nahi
    await on.access_token()
    assert on.has_write_scopes is True
    fake.refresh_scope = f"{GMAIL_READONLY} {CALENDAR_READONLY} {GMAIL_COMPOSE}"
    await on.access_token(force=True)
    assert on.has_write_scopes is False  # calendar.events missing
    await http.aclose()


async def test_exchange_code():
    fake = FakeGoogle()
    google, http = fake.oauth()
    grant = await google.exchange_code("good", "https://x/cb")
    assert grant.refresh_token == "rt-good" and grant.access_token == "owner-at"
    assert missing_scopes(grant.scopes) == []
    with pytest.raises(GoogleAuthError, match="refresh token nahi maana"):
        await google.exchange_code("bad", "https://x/cb")
    await http.aclose()


async def test_access_token_is_cached_until_expiry():
    now = [1000.0]
    fake = FakeGoogle()
    google, http = fake.oauth("rt-saved", clock=lambda: now[0])
    assert await google.access_token() == "at1"
    now[0] += 3000  # abhi 1 ghanta nahi hua
    assert await google.access_token() == "at1"
    assert fake.refresh_count == 1
    now[0] += 600  # expiry ke paas: naya token
    assert await google.access_token() == "at2"
    assert await google.access_token(force=True) == "at3"
    assert google.scopes == {GMAIL_READONLY, CALENDAR_READONLY}
    await http.aclose()


async def test_access_token_errors_are_friendly():
    fake = FakeGoogle()
    google, http = fake.oauth("")
    with pytest.raises(GoogleAuthError, match="GOOGLE_REFRESH_TOKEN"):
        await google.access_token()
    google, _ = fake.oauth("rt-saved")
    fake.refresh_error = "invalid_grant"
    with pytest.raises(GoogleAuthError, match="dobara 'Google connect karo'"):
        await google.access_token()
    await http.aclose()


async def test_account_email_lowercase():
    fake = FakeGoogle()
    google, http = fake.oauth("rt-saved")
    assert await google.account_email() == "owner@example.com"
    await http.aclose()


def test_setup_google_reasons(settings):
    assert _setup_google(settings, None) == (None, GOOGLE_OFF_NO_CONFIG)
    only_id = settings.model_copy(update={"google_oauth_client_id": "cid"})
    assert _setup_google(only_id, None)[1] == GOOGLE_OFF_NO_CONFIG
    from pydantic import SecretStr

    both = settings.model_copy(update={
        "google_oauth_client_id": "cid", "google_oauth_client_secret": SecretStr("s")})
    google, reason = _setup_google(both, None)
    assert reason is None and not google.connected
    full = both.model_copy(update={"google_refresh_token": SecretStr(" rt \n")})
    assert _setup_google(full, None)[0].connected
    assert _setup_google(full, None)[0].write_enabled is False  # default off
    on = full.model_copy(update={"google_write_enabled": True})
    assert _setup_google(on, None)[0].write_enabled is True
