"""Sign-in throttles beyond the (account, IP) lockout, session-call throttles
on refresh and sign-out, and the absolute lifetime of one sign-in.

The suite runs these limiters with very high limits (conftest); each test here
lowers the one it exercises on the shared singleton.
"""
import asyncio
from datetime import timedelta
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update

from app.core.config import settings
from app.core.login_rate_limit import (
    get_login_account_limiter,
    get_login_ip_limiter,
    get_session_call_limiters,
)
from app.models.base import utc_now

STRONG = "CorrectHorse-42!"
WRONG = "Wrong-password-99"


def _signup(client, org_name: str, email: str) -> dict:
    resp = client.post("/organizations", json={
        "org_name": org_name, "admin_email": email, "admin_name": "Owner", "password": STRONG})
    assert resp.status_code == 201, resp.text
    return resp.json()


def _login(client, email, password=STRONG):
    return client.post("/auth/login", json={"email": email, "password": password})


def _client_from(client, ip: str) -> TestClient:
    return TestClient(client.app, raise_server_exceptions=False, client=(ip, 5555))


def _db(session_factory, fn):
    async def _go():
        async with session_factory() as db:
            result = await fn(db)
            await db.commit()
            return result
    return asyncio.run(_go())


@pytest.fixture()
def limit(monkeypatch):
    """Lower one limiter's threshold for this test only."""
    def _set(limiter, n: int):
        monkeypatch.setattr(limiter, "max_attempts", n)
        return limiter
    return _set


# ── Sign-in: one network against many accounts ───────────────────────────────

def test_one_network_failing_against_many_accounts_is_locked(client, limit):
    limit(get_login_ip_limiter(), 3)
    _signup(client, "Spray Target", "owner@spray.example.com")
    for i in range(3):
        assert _login(client, f"guess{i}@spray.example.com", WRONG).status_code == 401

    # Even the right password for a different account is refused from this network.
    resp = _login(client, "owner@spray.example.com")
    assert resp.status_code == 429
    assert resp.json()["detail"]["code"] == "too_many_login_attempts"
    assert int(resp.headers["Retry-After"]) > 0

    # Another network is unaffected.
    with _client_from(client, "203.0.113.20") as other:
        assert _login(other, "owner@spray.example.com").status_code == 200


def test_successful_sign_in_does_not_clear_the_network_counter(client, limit):
    limit(get_login_ip_limiter(), 3)
    _signup(client, "Own Account", "mine@ipcount.example.com")
    for i in range(2):
        assert _login(client, f"victim{i}@ipcount.example.com", WRONG).status_code == 401
    assert _login(client, "mine@ipcount.example.com").status_code == 200
    assert _login(client, "victim9@ipcount.example.com", WRONG).status_code == 401
    assert _login(client, "mine@ipcount.example.com").status_code == 429


# ── Sign-in: one account from many networks ──────────────────────────────────

def test_one_account_failing_from_many_networks_is_locked(client, limit):
    limit(get_login_account_limiter(), 3)
    _signup(client, "Distributed", "owner@distributed.example.com")
    for n, ip in enumerate(("198.51.100.1", "198.51.100.2", "198.51.100.3")):
        with _client_from(client, ip) as c:
            assert _login(c, "owner@distributed.example.com", WRONG).status_code == 401, n

    with _client_from(client, "198.51.100.4") as fresh:
        resp = _login(fresh, "owner@distributed.example.com")
    assert resp.status_code == 429
    assert resp.json()["detail"]["code"] == "too_many_login_attempts"

    # Other accounts on those networks still sign in.
    _signup(client, "Bystander", "owner@bystander.example.com")
    assert _login(client, "owner@bystander.example.com").status_code == 200


def test_unknown_accounts_are_counted_the_same(client, limit):
    """Throttling must not reveal which addresses are registered."""
    limit(get_login_account_limiter(), 2)
    for ip in ("198.51.100.11", "198.51.100.12"):
        with _client_from(client, ip) as c:
            assert _login(c, "ghost@nowhere.example.com", WRONG).status_code == 401
    with _client_from(client, "198.51.100.13") as c:
        assert _login(c, "ghost@nowhere.example.com", WRONG).status_code == 429


def test_successful_sign_in_clears_the_account_counter(client, limit):
    limit(get_login_account_limiter(), 3)
    _signup(client, "Typo", "owner@typo.example.com")
    for _ in range(2):
        assert _login(client, "owner@typo.example.com", WRONG).status_code == 401
    assert _login(client, "owner@typo.example.com").status_code == 200
    for _ in range(2):
        assert _login(client, "owner@typo.example.com", WRONG).status_code == 401
    assert _login(client, "owner@typo.example.com").status_code == 200


def test_password_reset_lifts_the_account_lock(client, limit, monkeypatch):
    limit(get_login_account_limiter(), 2)
    _signup(client, "Reset Unlock", "owner@unlock.example.com")
    for ip in ("198.51.100.21", "198.51.100.22"):
        with _client_from(client, ip) as c:
            assert _login(c, "owner@unlock.example.com", WRONG).status_code == 401
    assert _login(client, "owner@unlock.example.com").status_code == 429

    links: list[str] = []
    monkeypatch.setattr("app.api.auth.is_email_configured", lambda: True)
    monkeypatch.setattr("app.api.auth.send_password_reset_email", lambda to, link: links.append(link) or True)
    monkeypatch.setattr("app.api.auth.send_password_changed_email", lambda *a, **k: True)
    assert client.post("/auth/forgot-password", json={"email": "owner@unlock.example.com"}).status_code == 200
    token = parse_qs(urlparse(links[-1]).query)["token"][0]
    new_password = "Brand-new-pass-77"
    assert client.post("/auth/reset-password",
                       json={"token": token, "new_password": new_password}).status_code == 200

    with _client_from(client, "198.51.100.23") as c:
        assert _login(c, "owner@unlock.example.com", new_password).status_code == 200


# ── Refresh and sign-out ─────────────────────────────────────────────────────

def test_refresh_is_rate_limited_per_network(client, limit):
    refresh_limiter, _ = get_session_call_limiters()
    limit(refresh_limiter, 3)
    token = _signup(client, "Refresh Flood", "owner@refreshflood.example.com")["refresh_token"]
    for _ in range(3):
        resp = client.post("/auth/refresh", json={"refresh_token": token})
        assert resp.status_code == 200
        token = resp.json()["refresh_token"]

    resp = client.post("/auth/refresh", json={"refresh_token": token})
    assert resp.status_code == 429
    assert resp.json()["detail"]["code"] == "too_many_requests"
    assert int(resp.headers["Retry-After"]) > 0

    # The refused call did not use up the token: it still works from elsewhere.
    with _client_from(client, "203.0.113.30") as other:
        assert other.post("/auth/refresh", json={"refresh_token": token}).status_code == 200


def test_refresh_throttle_counts_garbage_tokens(client, limit):
    refresh_limiter, _ = get_session_call_limiters()
    limit(refresh_limiter, 2)
    for _ in range(2):
        assert client.post("/auth/refresh", json={"refresh_token": "nope"}).status_code == 401
    assert client.post("/auth/refresh", json={"refresh_token": "nope"}).status_code == 429


def test_logout_is_rate_limited_per_network(client, limit):
    _, logout_limiter = get_session_call_limiters()
    limit(logout_limiter, 2)
    for _ in range(2):
        assert client.post("/auth/logout", json={"refresh_token": "random"}).status_code == 204
    resp = client.post("/auth/logout", json={"refresh_token": "random"})
    assert resp.status_code == 429
    assert resp.json()["detail"]["code"] == "too_many_requests"

    # A real sign-out from another network still goes through.
    body = _signup(client, "Logout Ok", "owner@logoutok.example.com")
    with _client_from(client, "203.0.113.31") as other:
        assert other.post("/auth/logout", json={"refresh_token": body["refresh_token"]}).status_code == 204
        assert other.post("/auth/refresh", json={"refresh_token": body["refresh_token"]}).status_code == 401


# ── Absolute lifetime of one sign-in ─────────────────────────────────────────

def _set_signed_in_at(session_factory, user_id: str, days_ago: float):
    from app.models.org import RefreshSessionORM
    _db(session_factory, lambda db: db.execute(
        update(RefreshSessionORM).where(RefreshSessionORM.user_id == user_id)
        .values(signed_in_at=utc_now() - timedelta(days=days_ago))))


def _session(session_factory, user_id: str, status: str = "active"):
    from app.models.org import RefreshSessionORM

    async def _q(db):
        return (await db.execute(select(RefreshSessionORM).where(
            RefreshSessionORM.user_id == user_id, RefreshSessionORM.status == status))).scalar_one()
    return _db(session_factory, _q)


def test_sign_in_records_when_it_started(client, session_factory):
    body = _signup(client, "Started", "owner@started.example.com")
    first = _session(session_factory, body["user_id"])
    assert first.signed_in_at is not None

    rotated = client.post("/auth/refresh", json={"refresh_token": body["refresh_token"]})
    assert rotated.status_code == 200
    second = _session(session_factory, body["user_id"])
    assert second.id != first.id
    assert second.signed_in_at == first.signed_in_at


def test_refresh_never_extends_past_the_absolute_lifetime(client, session_factory):
    body = _signup(client, "Near Cap", "owner@nearcap.example.com")
    max_days = int(settings.SESSION_MAX_LIFETIME_DAYS)
    _set_signed_in_at(session_factory, body["user_id"], days_ago=max_days - 1)

    resp = client.post("/auth/refresh", json={"refresh_token": body["refresh_token"]})
    assert resp.status_code == 200
    renewed = _session(session_factory, body["user_id"])
    assert renewed.expires_at <= renewed.signed_in_at + timedelta(days=max_days)
    assert renewed.expires_at < utc_now() + timedelta(days=int(settings.REFRESH_TOKEN_TTL_DAYS))


def test_sign_in_older_than_the_absolute_lifetime_must_sign_in_again(client, session_factory):
    body = _signup(client, "Too Old", "owner@tooold.example.com")
    _set_signed_in_at(session_factory, body["user_id"], days_ago=int(settings.SESSION_MAX_LIFETIME_DAYS) + 1)

    resp = client.post("/auth/refresh", json={"refresh_token": body["refresh_token"]})
    assert resp.status_code == 401
    assert resp.json()["detail"]["code"] == "refresh_token_expired"
    assert _login(client, "owner@tooold.example.com").status_code == 200


def test_sessions_from_before_the_column_use_their_creation_time(client, session_factory):
    from app.models.org import RefreshSessionORM
    body = _signup(client, "Legacy Row", "owner@legacyrow.example.com")
    old = utc_now() - timedelta(days=int(settings.SESSION_MAX_LIFETIME_DAYS) + 1)
    _db(session_factory, lambda db: db.execute(
        update(RefreshSessionORM).where(RefreshSessionORM.user_id == body["user_id"])
        .values(signed_in_at=None, created_at=old)))
    resp = client.post("/auth/refresh", json={"refresh_token": body["refresh_token"]})
    assert resp.status_code == 401
