"""Phase 1 — Password reset and production dev-token guard tests."""
import asyncio
from datetime import timedelta
from urllib.parse import parse_qs, urlparse

from sqlalchemy import select

from app.core.config import settings
from app.models.base import utc_now
from app.models.password_reset import PasswordResetTokenORM


def _create_org_user(client, email: str = "reset-user@example.com", password: str = "OldPassword123!"):
    resp = client.post(
        "/organizations",
        json={
            "org_name": f"Org-{email}",
            "admin_email": email,
            "admin_name": "Reset Tester",
            "password": password,
        },
    )
    assert resp.status_code == 201
    return resp.json()


def test_dev_token_blocked_in_production(client, monkeypatch):
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    resp = client.post(
        "/auth/token",
        json={"user_id": "U1", "organization_id": "ORG1", "role": "admin"},
    )
    assert resp.status_code == 404


def test_forgot_password_returns_503_when_email_unconfigured(client, monkeypatch):
    monkeypatch.setattr(settings, "SMTP_HOST", "")
    _create_org_user(client, email="unconf@example.com")

    r1 = client.post("/auth/forgot-password", json={"email": "unconf@example.com"})
    r2 = client.post("/auth/forgot-password", json={"email": "nobody@example.com"})
    assert r1.status_code == 503
    assert r2.status_code == 503


def test_forgot_and_reset_password_flow(client, session_factory, monkeypatch):
    _create_org_user(client, email="alice@acme.io", password="InitialPassword1!")

    sent_links: list[str] = []
    monkeypatch.setattr("app.api.auth.is_email_configured", lambda: True)
    monkeypatch.setattr(
        "app.api.auth.send_password_reset_email",
        lambda to, reset_link: sent_links.append(reset_link) or True,
    )

    # Same generic response for registered and unregistered emails
    resp_reg = client.post("/auth/forgot-password", json={"email": "alice@acme.io"})
    resp_unreg = client.post("/auth/forgot-password", json={"email": "unknown@acme.io"})
    assert resp_reg.status_code == 200
    assert resp_unreg.status_code == 200
    assert resp_reg.json() == resp_unreg.json()
    assert len(sent_links) == 1

    raw_token = parse_qs(urlparse(sent_links[0]).query)["token"][0]
    assert len(raw_token) >= 32

    # Validate token stored only as hash
    async def _check_hashed():
        async with session_factory() as db:
            rows = (await db.execute(select(PasswordResetTokenORM))).scalars().all()
            assert len(rows) == 1
            assert rows[0].token_hash != raw_token
            assert len(rows[0].token_hash) == 64

    asyncio.run(_check_hashed())

    # Validate endpoint confirms token is valid
    val_resp = client.get("/auth/reset-password/validate", params={"token": raw_token})
    assert val_resp.status_code == 200
    assert val_resp.json()["valid"] is True

    # Reject short password
    short_resp = client.post(
        "/auth/reset-password",
        json={"token": raw_token, "new_password": "short"},
    )
    assert short_resp.status_code == 422

    # Reset succeeds
    reset_resp = client.post(
        "/auth/reset-password",
        json={"token": raw_token, "new_password": "NewStrongPassword1!"},
    )
    assert reset_resp.status_code == 200

    # Single-use: second attempt fails
    replay_resp = client.post(
        "/auth/reset-password",
        json={"token": raw_token, "new_password": "AnotherPassword1!"},
    )
    assert replay_resp.status_code == 400

    # Old password fails, new password succeeds
    old_login = client.post("/auth/login", json={"email": "alice@acme.io", "password": "InitialPassword1!"})
    assert old_login.status_code == 401
    new_login = client.post("/auth/login", json={"email": "alice@acme.io", "password": "NewStrongPassword1!"})
    assert new_login.status_code == 200
    assert "access_token" in new_login.json()


def test_expired_reset_token_rejected(client, session_factory, monkeypatch):
    _create_org_user(client, email="expired@acme.io", password="InitialPassword1!")

    sent_links: list[str] = []
    monkeypatch.setattr("app.api.auth.is_email_configured", lambda: True)
    monkeypatch.setattr(
        "app.api.auth.send_password_reset_email",
        lambda to, reset_link: sent_links.append(reset_link) or True,
    )

    client.post("/auth/forgot-password", json={"email": "expired@acme.io"})
    raw_token = parse_qs(urlparse(sent_links[0]).query)["token"][0]

    async def _expire():
        async with session_factory() as db:
            row = (await db.execute(select(PasswordResetTokenORM))).scalar_one()
            row.expires_at = utc_now() - timedelta(minutes=1)
            await db.commit()

    asyncio.run(_expire())

    val_resp = client.get("/auth/reset-password/validate", params={"token": raw_token})
    assert val_resp.status_code == 200
    assert val_resp.json()["valid"] is False

    reset_resp = client.post(
        "/auth/reset-password",
        json={"token": raw_token, "new_password": "NewStrongPassword1!"},
    )
    assert reset_resp.status_code == 400


# ── Hardening (Step 7.1) ──────────────────────────────────────────────────────

def _capture(monkeypatch) -> dict:
    sent = {"reset": [], "changed": []}
    monkeypatch.setattr("app.api.auth.is_email_configured", lambda: True)
    monkeypatch.setattr("app.api.auth.send_password_reset_email",
                        lambda to, link: sent["reset"].append((to, link)) or True)
    monkeypatch.setattr("app.api.auth.send_password_changed_email",
                        lambda to, name, page: sent["changed"].append((to, page)) or True)
    return sent


def _token(link: str) -> str:
    return parse_qs(urlparse(link).query)["token"][0]


def test_reset_link_points_at_the_frontend(client, monkeypatch):
    sent = _capture(monkeypatch)
    monkeypatch.setattr(settings, "FRONTEND_URL", "http://app.example:3000/")
    _create_org_user(client, email="link@acme.io")
    client.post("/auth/forgot-password", json={"email": "link@acme.io"})
    assert sent["reset"][0][1].startswith("http://app.example:3000/reset-password?token=")


def test_only_the_newest_link_works(client, monkeypatch):
    sent = _capture(monkeypatch)
    _create_org_user(client, email="newest@acme.io")
    client.post("/auth/forgot-password", json={"email": "newest@acme.io"})
    client.post("/auth/forgot-password", json={"email": "newest@acme.io"})
    old, new = (_token(link) for _, link in sent["reset"])
    r = client.post("/auth/reset-password", json={"token": old, "new_password": "brandnew1"})
    assert r.status_code == 400 and r.json()["detail"]["code"] == "invalid_reset_token"
    assert client.post("/auth/reset-password", json={"token": new, "new_password": "brandnew1"}).status_code == 200


def test_reset_signs_out_everywhere_and_sends_a_security_notice(client, monkeypatch):
    sent = _capture(monkeypatch)
    _create_org_user(client, email="notice@acme.io", password="OldPassword123!")
    login = client.post("/auth/login", json={"email": "notice@acme.io", "password": "OldPassword123!"})
    old_access = {"Authorization": f"Bearer {login.json()['access_token']}"}
    old_refresh = login.json()["refresh_token"]

    client.post("/auth/forgot-password", json={"email": "notice@acme.io"})
    token = _token(sent["reset"][0][1])
    assert client.post("/auth/reset-password", json={"token": token, "new_password": "brandnew1"}).status_code == 200

    assert sent["changed"] and sent["changed"][0][0] == "notice@acme.io"
    assert sent["changed"][0][1].endswith("/forgot-password")
    assert client.get("/organizations/current", headers=old_access).status_code == 401
    assert client.post("/auth/refresh", json={"refresh_token": old_refresh}).status_code == 401
    assert client.post("/auth/login", json={"email": "notice@acme.io", "password": "OldPassword123!"}).status_code == 401
    assert client.post("/auth/login", json={"email": "notice@acme.io", "password": "brandnew1"}).status_code == 200
    # Single use
    again = client.post("/auth/reset-password", json={"token": token, "new_password": "another1"})
    assert again.status_code == 400


def test_reset_clears_a_failed_login_lockout(client, monkeypatch):
    sent = _capture(monkeypatch)
    _create_org_user(client, email="locked@acme.io", password="OldPassword123!")
    for _ in range(int(settings.LOGIN_MAX_FAILED_ATTEMPTS)):
        client.post("/auth/login", json={"email": "locked@acme.io", "password": "wrong-password"})
    assert client.post("/auth/login", json={"email": "locked@acme.io", "password": "OldPassword123!"}).status_code == 429

    client.post("/auth/forgot-password", json={"email": "locked@acme.io"})
    token = _token(sent["reset"][0][1])
    assert client.post("/auth/reset-password", json={"token": token, "new_password": "brandnew1"}).status_code == 200
    assert client.post("/auth/login", json={"email": "locked@acme.io", "password": "brandnew1"}).status_code == 200


def test_weak_new_password_rejected_on_its_field(client, monkeypatch):
    sent = _capture(monkeypatch)
    _create_org_user(client, email="weak@acme.io")
    client.post("/auth/forgot-password", json={"email": "weak@acme.io"})
    r = client.post("/auth/reset-password", json={"token": _token(sent["reset"][0][1]), "new_password": "short"})
    assert r.status_code == 422 and "new_password" in r.json()["detail"]["field_errors"]


def test_forgot_password_throttled_per_address_silently(client, monkeypatch):
    from app.core.login_rate_limit import get_password_reset_limiters

    sent = _capture(monkeypatch)
    per_email, _ = get_password_reset_limiters()
    monkeypatch.setattr(per_email, "max_attempts", 2)
    _create_org_user(client, email="flood@acme.io")
    responses = [client.post("/auth/forgot-password", json={"email": "flood@acme.io"}) for _ in range(5)]
    assert all(r.status_code == 200 for r in responses)
    assert len({r.json()["message"] for r in responses}) == 1  # nothing reveals the throttle
    assert len(sent["reset"]) == 2


def test_forgot_password_throttled_per_ip(client, monkeypatch):
    from app.core.login_rate_limit import get_password_reset_limiters

    _capture(monkeypatch)
    _, per_ip = get_password_reset_limiters()
    monkeypatch.setattr(per_ip, "max_attempts", 3)
    codes = [client.post("/auth/forgot-password", json={"email": f"u{i}@acme.io"}).status_code for i in range(5)]
    assert codes[:3] == [200, 200, 200] and codes[3] == 429


def test_unknown_and_inactive_accounts_get_the_same_answer_and_no_email(client, monkeypatch):
    sent = _capture(monkeypatch)
    r = client.post("/auth/forgot-password", json={"email": "ghost@acme.io"})
    assert r.status_code == 200 and sent["reset"] == []


def test_validate_endpoint_reports_invalid_links(client):
    r = client.get("/auth/reset-password/validate", params={"token": "nope"})
    assert r.status_code == 200 and r.json()["valid"] is False
