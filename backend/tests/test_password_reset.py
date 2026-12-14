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
