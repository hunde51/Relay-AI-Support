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


def _verify(client, resp, code):
    return client.post("/auth/verify-email", json={"code": code}, headers=_h(resp))


def _wrong(code: str) -> str:
    return f"{(int(code) + 1) % 1_000_000:06d}"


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


# ── Verification ─────────────────────────────────────────────────────────────

def test_signup_emails_a_six_digit_code_and_the_code_verifies(client, outbox, required):
    r = _signup(client, "flow@verify.io")
    assert r.status_code == 201 and r.json()["email_verified"] is False
    assert len(outbox) == 1 and outbox[0]["to"] == "flow@verify.io"
    code = outbox[0]["code"]
    assert len(code) == 6 and code.isdigit()

    me = client.get("/auth/me", headers=_h(r)).json()
    assert me["email_verified"] is False and me["email_verification_required"] is True

    ok = _verify(client, r, code)
    assert ok.status_code == 200 and ok.json()["email_verified"] is True
    assert client.get("/auth/me", headers=_h(r)).json()["email_verified"] is True
    # Verified users are no longer gated.
    assert client.get("/organizations/current", headers=_h(r)).status_code == 200


def test_code_is_not_stored_in_clear(client, outbox, required, session_factory):
    import asyncio
    from sqlalchemy import select
    from app.models.email_verification import EmailVerificationTokenORM

    _signup(client, "hash@verify.io")

    async def _hashes():
        async with session_factory() as db:
            return (await db.execute(select(EmailVerificationTokenORM.token_hash))).scalars().all()

    hashes = asyncio.run(_hashes())
    assert hashes and outbox[0]["code"] not in hashes[0] and len(hashes[0]) == 64


def test_unverified_user_is_blocked_from_the_portal(client, outbox, required):
    r = _signup(client, "gate@verify.io")
    for path in ("/organizations/current", "/api-keys", "/tickets", "/members"):
        resp = client.get(path, headers=_h(r))
        assert resp.status_code == 403, path
        assert resp.json()["detail"]["code"] == "email_not_verified"
    assert client.get("/auth/me", headers=_h(r)).status_code == 200


def test_wrong_code_counts_attempts_then_burns_the_code(client, outbox, required):
    r = _signup(client, "wrong@verify.io")
    good = outbox[0]["code"]
    bad = _wrong(good)
    for left in (4, 3, 2, 1):
        resp = _verify(client, r, bad)
        assert resp.status_code == 400
        assert resp.json()["detail"]["code"] == "invalid_verification_code"
        assert f"{left} attempt" in resp.json()["detail"]["field_errors"]["code"]
    locked = _verify(client, r, bad)
    assert locked.json()["detail"]["code"] == "verification_code_locked"
    # Even the right code no longer works: a new one must be requested.
    assert _verify(client, r, good).json()["detail"]["code"] == "verification_code_expired"


@pytest.mark.parametrize("code", ["", "12345", "1234567", "abcdef"])
def test_malformed_code_rejected_without_using_an_attempt(client, outbox, required, code):
    r = _signup(client, f"fmt{len(code)}{code[:1]}@verify.io")
    resp = _verify(client, r, code)
    assert resp.status_code == 422 and "code" in resp.json()["detail"]["field_errors"]
    assert _verify(client, r, outbox[0]["code"]).status_code == 200


def test_code_with_spaces_accepted(client, outbox, required):
    r = _signup(client, "spaces@verify.io")
    code = outbox[0]["code"]
    assert _verify(client, r, f"{code[:3]} {code[3:]}").status_code == 200


def test_expired_code_rejected(client, outbox, required, monkeypatch):
    from datetime import timedelta
    import app.api.auth as auth_mod

    r = _signup(client, "late@verify.io")
    real_now = auth_mod.utc_now
    monkeypatch.setattr(auth_mod, "utc_now", lambda: real_now() + timedelta(minutes=16))
    resp = _verify(client, r, outbox[0]["code"])
    assert resp.json()["detail"]["code"] == "verification_code_expired"


def test_codes_are_per_user(client, outbox, required):
    a = _signup(client, "a@peruser.io")
    b = _signup(client, "b@peruser.io")
    code_a = outbox[0]["code"]
    if code_a != outbox[1]["code"]:
        assert _verify(client, b, code_a).status_code == 400
    assert _verify(client, a, code_a).status_code == 200


def test_verify_requires_sign_in(client):
    assert client.post("/auth/verify-email", json={"code": "123456"}).status_code == 401
    assert client.post("/auth/verify-email/resend").status_code == 401


def test_not_enforced_without_email_provider(client, outbox, monkeypatch):
    """Local development without Resend/SMTP is never stuck behind a code it cannot receive."""
    monkeypatch.setattr(settings, "EMAIL_VERIFICATION_REQUIRED", None)  # the real default
    r = _signup(client, "devmode@verify.io")
    assert client.get("/auth/me", headers=_h(r)).json()["email_verification_required"] is False
    assert client.get("/organizations/current", headers=_h(r)).status_code == 200
    assert client.post("/api-keys", json={"name": "p", "environment": "production",
                                          "scopes": ["tickets:read"]}, headers=_h(r)).status_code == 201


def test_resend_replaces_old_code_and_is_rate_limited(client, outbox, required, monkeypatch):
    monkeypatch.setattr("app.api.auth.is_email_configured", lambda: True)
    monkeypatch.setattr(get_verify_resend_rate_limiter(), "max_attempts", 2)
    r = _signup(client, "resend@verify.io")
    first = outbox[0]["code"]

    resp = client.post("/auth/verify-email/resend", headers=_h(r))
    assert resp.status_code == 200 and resp.json()["sent"] is True
    assert len(outbox) == 2
    if first != outbox[1]["code"]:
        assert _verify(client, r, first).status_code == 400  # replaced

    assert client.post("/auth/verify-email/resend", headers=_h(r)).status_code == 200
    limited = client.post("/auth/verify-email/resend", headers=_h(r))
    assert limited.status_code == 429
    assert limited.json()["detail"]["code"] == "too_many_verification_emails"

    assert _verify(client, r, outbox[-1]["code"]).status_code == 200
    done = client.post("/auth/verify-email/resend", headers=_h(r))
    assert done.status_code == 200 and done.json()["email_verified"] is True


def test_resend_without_email_provider_reports_503(client, outbox, required):
    r = _signup(client, "noprovider@verify.io")
    resp = client.post("/auth/verify-email/resend", headers=_h(r))
    assert resp.status_code == 503
    assert resp.json()["detail"]["code"] == "email_unavailable"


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
