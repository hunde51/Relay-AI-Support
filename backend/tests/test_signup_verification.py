"""Signup throttling, name/password rules, email verification and Resend delivery."""
from __future__ import annotations

import pytest

from app.core.config import settings
from app.core.login_rate_limit import get_signup_rate_limiter, get_verify_resend_rate_limiter

PASSWORD = "eightchr"  # exactly the minimum (8)


def _signup(client, email: str, *, name: str = "Owner", org: str = "Verify Co", password: str = PASSWORD):
    return client.post("/organizations", json={
        "org_name": org, "admin_email": email, "admin_name": name, "password": password,
    })


def _h(resp) -> dict:
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


@pytest.fixture
def outbox(monkeypatch):
    """Capture verification codes instead of sending them."""
    sent: list[dict] = []

    def _fake(to, name, code, ttl_minutes=15):
        sent.append({"to": to, "name": name, "code": code})
        return True

    monkeypatch.setattr("app.api.auth.send_verification_email", _fake)
    return sent


@pytest.fixture
def required(monkeypatch):
    monkeypatch.setattr(settings, "EMAIL_VERIFICATION_REQUIRED", True)


def _complete(client, started, code):
    return client.post("/auth/signup/verify",
                       json={"signup_token": started.json()["signup_token"], "code": code})


def _wrong(code: str) -> str:
    return f"{(int(code) + 1) % 1_000_000:06d}"


def _count(session_factory, model, **where) -> int:
    import asyncio
    from sqlalchemy import func, select

    async def _run():
        async with session_factory() as db:
            stmt = select(func.count()).select_from(model)
            for k, v in where.items():
                stmt = stmt.where(getattr(model, k) == v)
            return (await db.execute(stmt)).scalar_one()

    return asyncio.run(_run())


# ── Signup rules ─────────────────────────────────────────────────────────────

def test_eight_character_password_is_enough(client, outbox):
    assert _signup(client, "eight@verify.io").status_code == 201
    r = _signup(client, "seven@verify.io", password="sevench")
    assert r.status_code == 422
    assert r.json()["detail"]["field_errors"]["password"] == "Password must be at least 8 characters."


def test_name_longer_than_100_characters_rejected_on_its_field(client, outbox):
    r = _signup(client, "long@verify.io", name="a" * 101)
    assert r.status_code == 422
    detail = r.json()["detail"]
    assert detail["code"] == "invalid_name"
    assert "admin_name" in detail["field_errors"]
    assert _signup(client, "ok@verify.io", name="a" * 100).status_code == 201


def test_blank_name_rejected(client, outbox):
    r = _signup(client, "blank@verify.io", name="   ")
    assert r.status_code == 422
    assert r.json()["detail"]["field_errors"]["admin_name"] == "Your name is required."


def test_signup_rate_limited_per_ip(client, outbox, monkeypatch):
    monkeypatch.setattr(get_signup_rate_limiter(), "max_attempts", 3)
    # Typos never count against the limit.
    for _ in range(5):
        assert _signup(client, "not-an-email").status_code == 422
    assert _signup(client, "a@limit.io").status_code == 201
    assert _signup(client, "a@limit.io").status_code == 409  # taken emails count
    assert _signup(client, "b@limit.io").status_code == 201
    blocked = _signup(client, "c@limit.io")
    assert blocked.status_code == 429
    assert blocked.json()["detail"]["code"] == "too_many_signups"
    assert int(blocked.headers["Retry-After"]) > 0


# ── Pending signup: nothing is written until the code is entered ─────────────

def test_signup_writes_no_user_or_org_until_code_entered(client, outbox, required, session_factory):
    from app.models.org import OrganizationORM, UserORM
    from app.models.pending_signup import PendingSignupORM

    started = _signup(client, "flow@verify.io", org="Flow Co")
    assert started.status_code == 202
    body = started.json()
    assert body["status"] == "verification_required" and body["email"] == "flow@verify.io"
    assert body["signup_token"] and "access_token" not in body
    assert _count(session_factory, UserORM, email="flow@verify.io") == 0
    assert _count(session_factory, OrganizationORM, name="Flow Co") == 0
    assert _count(session_factory, PendingSignupORM, email="flow@verify.io") == 1

    code = outbox[0]["code"]
    assert len(code) == 6 and code.isdigit()
    done = _complete(client, started, code)
    assert done.status_code == 201, done.text
    assert done.json()["access_token"] and done.json()["email_verified"] is True
    assert _count(session_factory, UserORM, email="flow@verify.io") == 1
    assert _count(session_factory, PendingSignupORM, email="flow@verify.io") == 0
    me = client.get("/auth/me", headers=_h(done)).json()
    assert me["email_verified"] is True and me["is_owner"] is True
    assert client.get("/organizations/current", headers=_h(done)).json()["name"] == "Flow Co"
    # The same signup can never be completed twice.
    assert _complete(client, started, code).json()["detail"]["code"] == "signup_expired"


def test_pending_signup_stores_only_hashes(client, outbox, required, session_factory):
    import asyncio
    from sqlalchemy import select
    from app.models.pending_signup import PendingSignupORM

    started = _signup(client, "hash@verify.io")

    async def _row():
        async with session_factory() as db:
            return (await db.execute(select(PendingSignupORM))).scalar_one()

    row = asyncio.run(_row())
    assert row.password_hash.startswith("$2") and PASSWORD not in row.password_hash
    assert outbox[0]["code"] not in row.code_hash and len(row.code_hash) == 64
    assert started.json()["signup_token"] not in row.signup_token_hash


def test_login_impossible_before_verification(client, outbox, required):
    _signup(client, "early@verify.io")
    assert client.post("/auth/login", json={"email": "early@verify.io", "password": PASSWORD}).status_code == 401


def test_wrong_code_counts_attempts_then_burns_the_code(client, outbox, required):
    started = _signup(client, "wrong@verify.io")
    good = outbox[0]["code"]
    bad = _wrong(good)
    for left in (4, 3, 2, 1):
        resp = _complete(client, started, bad)
        assert resp.status_code == 400
        assert resp.json()["detail"]["code"] == "invalid_verification_code"
        assert f"{left} attempt" in resp.json()["detail"]["field_errors"]["code"]
    assert _complete(client, started, bad).json()["detail"]["code"] == "verification_code_locked"
    assert _complete(client, started, good).json()["detail"]["code"] == "verification_code_expired"


@pytest.mark.parametrize("code", ["", "12345", "1234567", "abcdef"])
def test_malformed_code_rejected_without_using_an_attempt(client, outbox, required, code):
    started = _signup(client, f"fmt{len(code)}{code[:1]}@verify.io")
    resp = _complete(client, started, code)
    assert resp.status_code == 422 and "code" in resp.json()["detail"]["field_errors"]
    assert _complete(client, started, outbox[0]["code"]).status_code == 201


def test_code_with_spaces_accepted(client, outbox, required):
    started = _signup(client, "spaces@verify.io")
    code = outbox[0]["code"]
    assert _complete(client, started, f"{code[:3]} {code[3:]}").status_code == 201


def test_expired_code_rejected(client, outbox, required, monkeypatch):
    from datetime import timedelta
    import app.api.auth as auth_mod

    started = _signup(client, "late@verify.io")
    real_now = auth_mod.utc_now
    monkeypatch.setattr(auth_mod, "utc_now", lambda: real_now() + timedelta(minutes=16))
    assert _complete(client, started, outbox[0]["code"]).json()["detail"]["code"] == "verification_code_expired"


def test_pending_signup_expires_after_a_day(client, outbox, required, monkeypatch):
    from datetime import timedelta
    import app.api.auth as auth_mod

    started = _signup(client, "stale@verify.io")
    real_now = auth_mod.utc_now
    monkeypatch.setattr(auth_mod, "utc_now", lambda: real_now() + timedelta(hours=25))
    assert _complete(client, started, outbox[0]["code"]).json()["detail"]["code"] == "signup_expired"


def test_bad_signup_token_rejected(client):
    for token in ("", "nope"):
        r = client.post("/auth/signup/verify", json={"signup_token": token, "code": "123456"})
        assert r.status_code == 400 and r.json()["detail"]["code"] == "signup_expired"


def test_signing_up_again_replaces_the_pending_signup(client, outbox, required, session_factory):
    from app.models.pending_signup import PendingSignupORM

    first = _signup(client, "again@verify.io", org="Old Name")
    second = _signup(client, "again@verify.io", org="New Name")
    assert _count(session_factory, PendingSignupORM, email="again@verify.io") == 1
    assert _complete(client, first, outbox[0]["code"]).json()["detail"]["code"] == "signup_expired"
    done = _complete(client, second, outbox[1]["code"])
    assert done.status_code == 201
    assert client.get("/organizations/current", headers=_h(done)).json()["name"] == "New Name"


def test_existing_account_email_refused_at_start(client, outbox, required):
    started = _signup(client, "taken@verify.io")
    assert _complete(client, started, outbox[0]["code"]).status_code == 201
    again = _signup(client, "taken@verify.io")
    assert again.status_code == 409 and "admin_email" in again.json()["detail"]["field_errors"]


def test_resend_replaces_code_and_is_rate_limited(client, outbox, required, monkeypatch):
    monkeypatch.setattr("app.api.auth.is_email_configured", lambda: True)
    monkeypatch.setattr(get_verify_resend_rate_limiter(), "max_attempts", 2)
    started = _signup(client, "resend@verify.io")
    token = {"signup_token": started.json()["signup_token"]}
    first = outbox[0]["code"]

    r = client.post("/auth/signup/resend", json=token)
    assert r.status_code == 200 and r.json()["sent"] is True and len(outbox) == 2
    if first != outbox[1]["code"]:
        assert _complete(client, started, first).status_code == 400
    assert client.post("/auth/signup/resend", json=token).status_code == 200
    limited = client.post("/auth/signup/resend", json=token)
    assert limited.status_code == 429
    assert _complete(client, started, outbox[-1]["code"]).status_code == 201


def test_resend_without_email_provider_reports_503(client, outbox, required):
    started = _signup(client, "noprovider@verify.io")
    r = client.post("/auth/signup/resend", json={"signup_token": started.json()["signup_token"]})
    assert r.status_code == 503 and r.json()["detail"]["code"] == "email_unavailable"


def test_created_immediately_when_verification_not_required(client, outbox, monkeypatch):
    """Local development without Resend/SMTP: no code to receive, so the account is created at once."""
    monkeypatch.setattr(settings, "EMAIL_VERIFICATION_REQUIRED", None)  # the real default
    r = _signup(client, "devmode@verify.io")
    assert r.status_code == 201 and r.json()["access_token"]
    assert client.get("/auth/me", headers=_h(r)).json()["email_verification_required"] is False
    assert client.get("/organizations/current", headers=_h(r)).status_code == 200
    assert outbox == []


# ── Accounts created before verification existed (signed-in code flow) ──────

def _legacy_unverified(client, email):
    """An account that exists unverified (created while verification was off)."""
    return _signup(client, email)


def test_unverified_account_is_gated_and_can_verify_with_a_code(client, outbox, monkeypatch):
    r = _legacy_unverified(client, "legacy@verify.io")
    monkeypatch.setattr(settings, "EMAIL_VERIFICATION_REQUIRED", True)
    monkeypatch.setattr("app.api.auth.is_email_configured", lambda: True)
    for path in ("/organizations/current", "/api-keys", "/tickets"):
        resp = client.get(path, headers=_h(r))
        assert resp.status_code == 403 and resp.json()["detail"]["code"] == "email_not_verified", path
    assert client.post("/auth/verify-email/resend", headers=_h(r)).status_code == 200
    bad = client.post("/auth/verify-email", json={"code": _wrong(outbox[-1]["code"])}, headers=_h(r))
    assert bad.json()["detail"]["code"] == "invalid_verification_code"
    ok = client.post("/auth/verify-email", json={"code": outbox[-1]["code"]}, headers=_h(r))
    assert ok.status_code == 200
    assert client.get("/organizations/current", headers=_h(r)).status_code == 200


def test_signed_in_verify_requires_sign_in(client):
    assert client.post("/auth/verify-email", json={"code": "123456"}).status_code == 401
    assert client.post("/auth/verify-email/resend").status_code == 401


def test_invited_member_is_verified(client, outbox, monkeypatch):
    captured: dict = {}
    monkeypatch.setattr("app.api.invitations.send_invitation_email",
                        lambda **kw: captured.update(kw) or True)
    admin = _signup(client, "boss@invite-verify.io")
    assert client.post("/invitations", json={"email": "new@invite-verify.io", "role": "developer"},
                       headers=_h(admin)).status_code == 201
    acc = client.post("/invitations/accept", json={"token": captured["plain_token"], "name": "New",
                                                   "password": PASSWORD})
    assert acc.status_code in (200, 201), acc.text
    login = client.post("/auth/login", json={"email": "new@invite-verify.io", "password": PASSWORD})
    assert client.get("/auth/me", headers=_h(login)).json()["email_verified"] is True


def test_password_reset_link_also_verifies(client, outbox, monkeypatch):
    links: list[str] = []
    monkeypatch.setattr("app.api.auth.is_email_configured", lambda: True)
    monkeypatch.setattr("app.api.auth.send_password_reset_email", lambda to, link: links.append(link) or True)
    _signup(client, "reset@verify.io")
    assert client.post("/auth/forgot-password", json={"email": "reset@verify.io"}).status_code == 200
    token = links[0].split("token=", 1)[1]
    assert client.post("/auth/reset-password", json={"token": token, "new_password": "newpass99"}).status_code == 200
    login = client.post("/auth/login", json={"email": "reset@verify.io", "password": "newpass99"})
    assert client.get("/auth/me", headers=_h(login)).json()["email_verified"] is True


# ── Delivery ─────────────────────────────────────────────────────────────────

class _Resp:
    def __init__(self, status: int, text: str = "{}"):
        self.status_code = status
        self.text = text


def test_send_email_uses_resend_when_key_set(monkeypatch):
    from app.services import email_sender

    calls: list[dict] = []
    monkeypatch.setattr(settings, "RESEND_API_KEY", "re_test_key")
    monkeypatch.setattr(settings, "EMAIL_FROM", "RelayAI <onboarding@resend.dev>")
    monkeypatch.setattr(email_sender.httpx, "post",
                        lambda url, **kw: calls.append({"url": url, **kw}) or _Resp(200))
    assert email_sender.is_email_configured() is True
    assert email_sender.send_verification_email("u@x.io", "U", "123456") is True
    assert calls[0]["url"] == email_sender.RESEND_API_URL
    assert calls[0]["headers"]["Authorization"] == "Bearer re_test_key"
    assert calls[0]["json"]["to"] == ["u@x.io"]
    assert calls[0]["json"]["from"] == "RelayAI <onboarding@resend.dev>"
    assert "123456" in calls[0]["json"]["html"] and calls[0]["json"]["subject"].startswith("123456")

    monkeypatch.setattr(email_sender.httpx, "post", lambda url, **kw: _Resp(403, '{"message":"x"}'))
    assert email_sender.send_email("u@x.io", "s", "<p>b</p>") is False


def test_password_reset_email_goes_through_resend(monkeypatch):
    from app.services import email_sender

    calls: list[dict] = []
    monkeypatch.setattr(settings, "RESEND_API_KEY", "re_test_key")
    monkeypatch.setattr(email_sender.httpx, "post",
                        lambda url, **kw: calls.append(kw) or _Resp(200))
    assert email_sender.send_password_reset_email("u@x.io", "http://f/reset-password?token=t") is True
    assert "reset-password?token=t" in calls[0]["json"]["html"]


# ── CORS ─────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("origin", ["http://127.0.0.1:5174", "http://localhost:4321"])
def test_local_dev_origins_allowed_outside_production(client, origin):
    r = client.options("/organizations", headers={
        "Origin": origin, "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "content-type",
    })
    assert r.status_code == 200
    assert r.headers.get("access-control-allow-origin") == origin


def test_foreign_origin_refused(client):
    r = client.options("/organizations", headers={
        "Origin": "https://evil.example", "Access-Control-Request-Method": "POST",
    })
    assert r.headers.get("access-control-allow-origin") is None
