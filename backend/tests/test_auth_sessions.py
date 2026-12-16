"""Stage C — access-token versioning, refresh rotation/reuse, logout, reset."""
import asyncio
import hashlib
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlparse

import jwt
from sqlalchemy import select, update

from app.core.config import settings
from app.models.base import utc_now

STRONG = "CorrectHorse-42!"
PROTECTED = "/settings/workspace"


def _signup(client, org_name: str, email: str, password: str = STRONG):
    resp = client.post(
        "/organizations",
        json={"org_name": org_name, "admin_email": email, "admin_name": "Owner", "password": password},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def _login(client, email: str, password: str = STRONG):
    return client.post("/auth/login", json={"email": email, "password": password})


def _bearer(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def _refresh(client, refresh_token: str):
    return client.post("/auth/refresh", json={"refresh_token": refresh_token})


def _claims(token: str) -> dict:
    return jwt.decode(token, settings.JWT_SECRET, algorithms=["HS256"])


def _db(session_factory, fn):
    async def _go():
        async with session_factory() as db:
            result = await fn(db)
            await db.commit()
            return result
    return asyncio.run(_go())


def _sessions_for(session_factory, user_id: str):
    from app.models.org import RefreshSessionORM

    async def _q(db):
        rows = (await db.execute(
            select(RefreshSessionORM).where(RefreshSessionORM.user_id == user_id)
        )).scalars().all()
        return [(r.id, r.status, r.token_hash, r.rotated_from) for r in rows]
    return _db(session_factory, _q)


def _forge(user_id: str, org_id: str, role: str = "admin", **overrides) -> str:
    now = datetime.now(timezone.utc)
    payload = {"sub": user_id, "org": org_id, "role": role, "typ": "access", "ver": 0,
               "iat": now, "exp": now + timedelta(minutes=5)}
    payload.update(overrides)
    payload = {k: v for k, v in payload.items() if v is not None}
    return jwt.encode(payload, settings.JWT_SECRET, algorithm="HS256")


# ── Access tokens ─────────────────────────────────────────────────────────────

def test_login_issues_short_lived_versioned_access_token_and_refresh_token(client):
    _signup(client, "Claims Co", "owner@claims.example.com")
    body = _login(client, "owner@claims.example.com").json()
    assert body["refresh_token"] and body["expires_in"] == settings.ACCESS_TOKEN_TTL_MINUTES * 60
    assert 15 * 60 <= body["expires_in"] <= 30 * 60
    claims = _claims(body["access_token"])
    assert claims["typ"] == "access" and claims["ver"] == 0 and claims["sid"].startswith("RSN-")
    assert claims["exp"] - claims["iat"] == body["expires_in"]
    assert client.get(PROTECTED, headers=_bearer(body["access_token"])).status_code == 200


def test_refresh_token_is_stored_only_as_hash(client, session_factory):
    body = _signup(client, "Hash Co", "owner@hash.example.com")
    [(_, status, token_hash, _)] = _sessions_for(session_factory, body["user_id"])
    assert status == "active"
    assert token_hash != body["refresh_token"]
    assert token_hash == hashlib.sha256(body["refresh_token"].encode()).hexdigest()


def test_token_without_version_claim_rejected(client):
    body = _signup(client, "No Ver", "owner@nover.example.com")
    tok = _forge(body["user_id"], body["organization_id"], ver=None)
    assert client.get(PROTECTED, headers=_bearer(tok)).status_code == 401


def test_legacy_token_without_type_rejected(client):
    """Pre-Step-4 8-hour tokens (no typ/ver) no longer authenticate."""
    body = _signup(client, "Legacy", "owner@legacy.example.com")
    tok = _forge(body["user_id"], body["organization_id"], typ=None, ver=None,
                 exp=datetime.now(timezone.utc) + timedelta(hours=8))
    assert client.get(PROTECTED, headers=_bearer(tok)).status_code == 401


def test_token_with_stale_version_rejected(client, session_factory):
    from app.models.org import UserORM
    body = _signup(client, "Stale", "owner@stale.example.com")
    _db(session_factory, lambda db: db.execute(
        update(UserORM).where(UserORM.id == body["user_id"]).values(token_version=3)))
    resp = client.get(PROTECTED, headers=_bearer(body["access_token"]))
    assert resp.status_code == 401
    assert resp.json()["detail"]["code"] == "session_revoked"


def test_expired_access_token_rejected(client):
    body = _signup(client, "Expired", "owner@expired.example.com")
    past = datetime.now(timezone.utc) - timedelta(minutes=1)
    tok = _forge(body["user_id"], body["organization_id"], iat=past - timedelta(minutes=15), exp=past)
    assert client.get(PROTECTED, headers=_bearer(tok)).status_code == 401


def test_dev_token_carries_version(client):
    body = _signup(client, "Dev Tok", "owner@devtok.example.com")
    resp = client.post("/auth/token", json={
        "user_id": body["user_id"], "organization_id": body["organization_id"], "role": "admin"})
    assert resp.status_code == 200
    assert resp.json().get("refresh_token") is None
    assert client.get(PROTECTED, headers=_bearer(resp.json()["access_token"])).status_code == 200


# ── Refresh rotation ─────────────────────────────────────────────────────────

def test_refresh_rotates_and_returns_working_pair(client, session_factory):
    body = _signup(client, "Rotate", "owner@rotate.example.com")
    resp = _refresh(client, body["refresh_token"])
    assert resp.status_code == 200
    new = resp.json()
    assert new["refresh_token"] != body["refresh_token"]
    assert new["user_id"] == body["user_id"] and new["organization_id"] == body["organization_id"]
    assert client.get(PROTECTED, headers=_bearer(new["access_token"])).status_code == 200

    rows = {r[0]: r for r in _sessions_for(session_factory, body["user_id"])}
    new_sid = _claims(new["access_token"])["sid"]
    old_sid = _claims(body["access_token"])["sid"]
    assert rows[old_sid][1] == "rotated"
    assert rows[new_sid][1] == "active" and rows[new_sid][3] == old_sid


def test_refresh_token_reuse_revokes_every_session(client, session_factory):
    body = _signup(client, "Reuse", "owner@reuse.example.com")
    first = _refresh(client, body["refresh_token"]).json()
    other_device = _login(client, "owner@reuse.example.com").json()

    replay = _refresh(client, body["refresh_token"])  # attacker replays the old token
    assert replay.status_code == 401
    assert replay.json()["detail"]["code"] == "refresh_token_reused"

    # Every session — including the legitimate rotated one and other devices — is dead.
    assert _refresh(client, first["refresh_token"]).status_code == 401
    assert _refresh(client, other_device["refresh_token"]).status_code == 401
    assert client.get(PROTECTED, headers=_bearer(first["access_token"])).status_code == 401
    assert client.get(PROTECTED, headers=_bearer(other_device["access_token"])).status_code == 401
    assert all(r[1] != "active" for r in _sessions_for(session_factory, body["user_id"]))
    # Signing in again still works.
    assert _login(client, "owner@reuse.example.com").status_code == 200


def test_unknown_refresh_token_rejected(client):
    resp = _refresh(client, "not-a-real-token")
    assert resp.status_code == 401
    assert resp.json()["detail"]["code"] == "invalid_refresh_token"
    assert set(resp.json()["detail"]) == {"code", "message", "field_errors", "request_id"}


def test_expired_refresh_token_rejected(client, session_factory):
    from app.models.org import RefreshSessionORM
    body = _signup(client, "Old Refresh", "owner@oldrefresh.example.com")
    _db(session_factory, lambda db: db.execute(
        update(RefreshSessionORM).where(RefreshSessionORM.user_id == body["user_id"])
        .values(expires_at=utc_now() - timedelta(seconds=1))))
    resp = _refresh(client, body["refresh_token"])
    assert resp.status_code == 401
    assert resp.json()["detail"]["code"] == "refresh_token_expired"


def test_refresh_rejected_for_suspended_org_without_consuming_token(client, session_factory):
    from app.models.org import OrganizationORM
    body = _signup(client, "Susp Refresh", "owner@susprefresh.example.com")

    def _status(value):
        return lambda db: db.execute(update(OrganizationORM)
                                     .where(OrganizationORM.id == body["organization_id"]).values(status=value))

    # Doc 20: the owner of a suspended company keeps a restricted session, so the refresh is
    # refused for a closed company (everyone) and the token stays usable afterwards.
    _db(session_factory, _status("closed"))
    resp = _refresh(client, body["refresh_token"])
    assert resp.status_code == 403
    assert resp.json()["detail"]["code"] == "organization_suspended"
    assert "access_token" not in resp.json()

    _db(session_factory, _status("active"))
    assert _refresh(client, body["refresh_token"]).status_code == 200


def test_refresh_rejected_for_deactivated_user(client, session_factory):
    from app.models.org import UserORM
    body = _signup(client, "Gone User", "owner@goneuser.example.com")
    _db(session_factory, lambda db: db.execute(
        update(UserORM).where(UserORM.id == body["user_id"]).values(is_active=False)))
    assert _refresh(client, body["refresh_token"]).status_code == 401


# ── Logout ───────────────────────────────────────────────────────────────────

def test_logout_revokes_current_session_and_access_token(client):
    body = _signup(client, "Bye", "owner@bye.example.com")
    resp = client.post("/auth/logout", headers=_bearer(body["access_token"]))
    assert resp.status_code == 204
    assert client.get(PROTECTED, headers=_bearer(body["access_token"])).status_code == 401
    after = _refresh(client, body["refresh_token"])
    assert after.status_code == 401
    assert after.json()["detail"]["code"] == "invalid_refresh_token"  # revoked, not "reused"


def test_logout_one_device_keeps_other_device_refreshable(client):
    _signup(client, "Two Devices", "owner@twodev.example.com")
    laptop = _login(client, "owner@twodev.example.com").json()
    phone = _login(client, "owner@twodev.example.com").json()

    assert client.post("/auth/logout", headers=_bearer(laptop["access_token"])).status_code == 204
    assert _refresh(client, laptop["refresh_token"]).status_code == 401
    # The phone's access token is invalidated (version bump) but it recovers via refresh.
    assert client.get(PROTECTED, headers=_bearer(phone["access_token"])).status_code == 401
    renewed = _refresh(client, phone["refresh_token"])
    assert renewed.status_code == 200
    assert client.get(PROTECTED, headers=_bearer(renewed.json()["access_token"])).status_code == 200


def test_logout_all_sessions(client):
    _signup(client, "Everywhere", "owner@everywhere.example.com")
    a = _login(client, "owner@everywhere.example.com").json()
    b = _login(client, "owner@everywhere.example.com").json()
    resp = client.post("/auth/logout", json={"all_sessions": True}, headers=_bearer(a["access_token"]))
    assert resp.status_code == 204
    assert _refresh(client, a["refresh_token"]).status_code == 401
    assert _refresh(client, b["refresh_token"]).status_code == 401


def test_logout_with_only_refresh_token(client):
    """A client whose access token already expired can still sign out."""
    body = _signup(client, "Refresh Only", "owner@refreshonly.example.com")
    resp = client.post("/auth/logout", json={"refresh_token": body["refresh_token"]})
    assert resp.status_code == 204
    assert _refresh(client, body["refresh_token"]).status_code == 401
    assert client.get(PROTECTED, headers=_bearer(body["access_token"])).status_code == 401


def test_logout_requires_some_credential_and_is_not_an_oracle(client):
    assert client.post("/auth/logout").status_code == 401
    assert client.post("/auth/logout", json={"refresh_token": "bogus"}).status_code == 204


def test_logout_cannot_revoke_another_users_session(client):
    alice = _signup(client, "Alice Co", "alice@cross.example.com")
    bob = _signup(client, "Bob Co", "bob@cross.example.com")
    resp = client.post("/auth/logout", json={"refresh_token": bob["refresh_token"]},
                       headers=_bearer(alice["access_token"]))
    assert resp.status_code == 204
    assert client.get(PROTECTED, headers=_bearer(bob["access_token"])).status_code == 200
    assert _refresh(client, bob["refresh_token"]).status_code == 200


# ── Password reset & other token-issuing flows ───────────────────────────────

def test_password_reset_invalidates_tokens_and_sessions(client, monkeypatch):
    body = _signup(client, "Reset Co", "owner@resetco.example.com")
    second = _login(client, "owner@resetco.example.com").json()

    links: list[str] = []
    monkeypatch.setattr("app.api.auth.is_email_configured", lambda: True)
    monkeypatch.setattr("app.api.auth.send_password_reset_email",
                        lambda to, reset_link: links.append(reset_link) or True)
    assert client.post("/auth/forgot-password", json={"email": "owner@resetco.example.com"}).status_code == 200
    raw = parse_qs(urlparse(links[0]).query)["token"][0]
    assert client.post("/auth/reset-password",
                       json={"token": raw, "new_password": "BrandNewPassword-7"}).status_code == 200

    for tokens in (body, second):
        assert client.get(PROTECTED, headers=_bearer(tokens["access_token"])).status_code == 401
        assert _refresh(client, tokens["refresh_token"]).status_code == 401
    assert _login(client, "owner@resetco.example.com", STRONG).status_code == 401
    fresh = _login(client, "owner@resetco.example.com", "BrandNewPassword-7")
    assert fresh.status_code == 200
    assert _claims(fresh.json()["access_token"])["ver"] >= 1


def test_invitation_accept_returns_working_session(client, monkeypatch):
    owner = _signup(client, "Invite Sess", "owner@invsess.example.com")
    captured: dict = {}
    monkeypatch.setattr("app.api.invitations.send_invitation_email",
                        lambda **kw: captured.update(kw) or True)
    assert client.post("/invitations", json={"email": "dev@invsess.example.com", "role": "developer"},
                       headers=_bearer(owner["access_token"])).status_code in (200, 201)
    resp = client.post("/invitations/accept",
                       json={"token": captured["plain_token"], "name": "Dev", "password": STRONG})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["refresh_token"] and body["expires_in"]
    assert client.get("/invitations/members", headers=_bearer(body["access_token"])).status_code in (200, 403)
    assert _refresh(client, body["refresh_token"]).status_code == 200
