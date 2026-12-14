"""Stage A — identity normalization, global email uniqueness, password policy."""
import asyncio

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.core.identity import (
    PASSWORD_MAX_BYTES,
    IdentityValidationError,
    normalize_email,
    validate_email,
    validate_password,
)

STRONG = "CorrectHorse-42!"


def _signup(client, org_name: str, email: str, password: str = STRONG):
    return client.post(
        "/organizations",
        json={"org_name": org_name, "admin_email": email, "admin_name": "Owner", "password": password},
    )


def _invite(client, monkeypatch, headers: dict, email: str, role: str = "developer"):
    """Create an invitation and capture the plain token from the email transport."""
    captured: dict = {}

    def _fake_send(**kwargs):
        captured.update(kwargs)
        return True

    monkeypatch.setattr("app.api.invitations.send_invitation_email", _fake_send)
    resp = client.post("/invitations", json={"email": email, "role": role}, headers=headers)
    return resp, captured.get("plain_token")


def _headers(resp) -> dict:
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def _count_users(session_factory, email: str) -> int:
    from app.models.org import UserORM

    async def _q():
        async with session_factory() as db:
            return (await db.execute(
                select(func.count()).select_from(UserORM).where(UserORM.email == email)
            )).scalar_one()
    return asyncio.run(_q())


# ── Unit: shared validators ──────────────────────────────────────────────────

def test_normalize_email_trims_and_lowercases():
    assert normalize_email("  Alice.Smith@Example.COM \t") == "alice.smith@example.com"
    assert normalize_email(None) == ""


@pytest.mark.parametrize("bad", ["", "   ", "no-at-sign", "a@b", "two@@x.com", "sp ace@x.com", "a@.com"])
def test_validate_email_rejects_invalid(bad):
    with pytest.raises(IdentityValidationError) as exc:
        validate_email(bad)
    assert exc.value.code == "invalid_email"


def test_validate_email_returns_normalized():
    assert validate_email(" Bob@Example.org ") == "bob@example.org"


def test_password_minimum_length():
    with pytest.raises(IdentityValidationError) as exc:
        validate_password("a" * 11)
    assert exc.value.code == "invalid_password"
    assert validate_password("a" * 12) == "a" * 12


def test_password_maximum_bytes_counts_utf8_bytes_not_characters():
    assert validate_password("a" * PASSWORD_MAX_BYTES)  # exactly 72 bytes OK
    with pytest.raises(IdentityValidationError):
        validate_password("a" * (PASSWORD_MAX_BYTES + 1))
    # 37 characters but 74 bytes — must be rejected, never truncated
    with pytest.raises(IdentityValidationError):
        validate_password("é" * 37)


# ── Signup ───────────────────────────────────────────────────────────────────

def test_signup_normalizes_email_and_login_is_case_insensitive(client, session_factory):
    resp = _signup(client, "Norm Co", "  Owner@Norm-Co.COM ")
    assert resp.status_code == 201
    assert _count_users(session_factory, "owner@norm-co.com") == 1

    login = client.post("/auth/login", json={"email": "OWNER@norm-co.com ", "password": STRONG})
    assert login.status_code == 200


def test_signup_invalid_email_returns_422_envelope(client):
    resp = _signup(client, "Bad Email Co", "not-an-email")
    assert resp.status_code == 422
    detail = resp.json()["detail"]
    assert detail["code"] == "invalid_email"
    assert "admin_email" in detail["field_errors"]
    assert set(detail) == {"code", "message", "field_errors", "request_id"}


@pytest.mark.parametrize("pw", ["short-pass1", "a" * 73, "é" * 37])
def test_signup_invalid_password_returns_422(client, pw):
    resp = _signup(client, "Weak Co", "weak@weak.io", password=pw)
    assert resp.status_code == 422
    detail = resp.json()["detail"]
    assert detail["code"] == "invalid_password"
    assert "password" in detail["field_errors"]


def test_global_email_uniqueness_case_variant_signup_conflicts(client, session_factory):
    assert _signup(client, "First Co", "same@shared.io").status_code == 201
    resp = _signup(client, "Second Co", "SAME@Shared.io ")
    assert resp.status_code == 409
    assert _count_users(session_factory, "same@shared.io") == 1


def test_database_enforces_global_email_uniqueness(session_factory, make_org):
    """Even code that bypasses the service checks cannot create a duplicate."""
    from app.models.org import UserORM

    async def _run():
        await make_org("ORG-UNIQ-A", "A", "uniq-a")
        await make_org("ORG-UNIQ-B", "B", "uniq-b")
        async with session_factory() as db:
            db.add(UserORM(organization_id="ORG-UNIQ-A", name="a", email="dup@x.io", role="admin"))
            await db.commit()
        async with session_factory() as db:
            db.add(UserORM(organization_id="ORG-UNIQ-B", name="b", email="dup@x.io", role="admin"))
            with pytest.raises(IntegrityError):
                await db.commit()

    asyncio.run(_run())


# ── Invitations ──────────────────────────────────────────────────────────────

def test_invite_email_registered_in_other_org_returns_409(client, session_factory, monkeypatch):
    _signup(client, "Other Org", "taken@other.io")
    admin = _signup(client, "Inviting Org", "boss@inviting.io")

    resp, token = _invite(client, monkeypatch, _headers(admin), " Taken@Other.io ")
    assert resp.status_code == 409
    assert resp.json()["detail"]["code"] == "email_already_registered"
    assert token is None
    assert _count_users(session_factory, "taken@other.io") == 1


def test_invite_invalid_email_returns_422(client, monkeypatch):
    admin = _signup(client, "Inv422 Org", "boss@inv422.io")
    resp, _ = _invite(client, monkeypatch, _headers(admin), "nope")
    assert resp.status_code == 422
    assert resp.json()["detail"]["code"] == "invalid_email"


def test_accept_invite_after_email_registered_elsewhere_returns_409(client, session_factory, monkeypatch):
    admin = _signup(client, "Race Org", "boss@race.io")
    resp, token = _invite(client, monkeypatch, _headers(admin), "late@joiner.io")
    assert resp.status_code == 201 and token

    # The invited address signs up its own company before accepting
    assert _signup(client, "Joiner Co", "late@joiner.io").status_code == 201

    accept = client.post("/invitations/accept", json={"token": token, "name": "Late", "password": STRONG})
    assert accept.status_code == 409
    assert accept.json()["detail"]["code"] == "email_already_registered"
    assert _count_users(session_factory, "late@joiner.io") == 1


def test_accept_invite_normalizes_and_creates_user(client, session_factory, monkeypatch):
    admin = _signup(client, "Welcome Org", "boss@welcome.io")
    resp, token = _invite(client, monkeypatch, _headers(admin), "New.Hire@Welcome.io")
    assert resp.status_code == 201
    accept = client.post("/invitations/accept", json={"token": token, "name": "New", "password": STRONG})
    assert accept.status_code == 200, accept.text
    assert _count_users(session_factory, "new.hire@welcome.io") == 1
    login = client.post("/auth/login", json={"email": "NEW.HIRE@welcome.io", "password": STRONG})
    assert login.status_code == 200


# ── Same password policy everywhere ──────────────────────────────────────────

def test_password_rules_identical_across_signup_invitation_and_reset(client, monkeypatch):
    weak = "elevenchars"  # 11 characters
    admin = _signup(client, "Policy Org", "boss@policy.io")
    _, token = _invite(client, monkeypatch, _headers(admin), "member@policy.io")

    r_signup = _signup(client, "Policy Two", "two@policy.io", password=weak)
    r_accept = client.post("/invitations/accept", json={"token": token, "name": "M", "password": weak})
    r_reset = client.post("/auth/reset-password", json={"token": "irrelevant", "new_password": weak})

    details = [r.json()["detail"] for r in (r_signup, r_accept, r_reset)]
    assert [r.status_code for r in (r_signup, r_accept, r_reset)] == [422, 422, 422]
    assert {d["code"] for d in details} == {"invalid_password"}
    assert len({d["message"] for d in details}) == 1

    too_long = "a" * 73
    for resp in (
        _signup(client, "Policy Three", "three@policy.io", password=too_long),
        client.post("/invitations/accept", json={"token": token, "name": "M", "password": too_long}),
        client.post("/auth/reset-password", json={"token": "irrelevant", "new_password": too_long}),
    ):
        assert resp.status_code == 422
        assert resp.json()["detail"]["code"] == "invalid_password"
