"""Doc 20 — platform administration business rules.

Roles and permissions, login/lockout/sessions, MFA, step-up, admin management, approvals,
bootstrap and CLI, audit (append-only, refused/failed, export), suspension, closure, company
export, support boundary and recovery safeguards. Emails are captured (never sent).
"""
from __future__ import annotations

import asyncio
import io
import json
import time
import zipfile
from datetime import datetime, timedelta

import pyotp
import pytest
from sqlalchemy import select, update

from platform_support import (
    BOOTSTRAP_SECRET,
    PASSWORD,
    SUPER_EMAIL,
    bootstrap,
    create_platform_admin,
    login,
    platform_headers,
    reauth_headers,
    role_headers,
    session_headers,
)

API = "/platform-admin/api"
PW = "Password123!"


def run(coro):
    return asyncio.run(coro)


def code(resp) -> str | None:
    detail = resp.json().get("detail")
    return detail.get("code") if isinstance(detail, dict) else None


def H(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def signup(client, name: str) -> dict:
    r = client.post("/organizations", json={"org_name": name, "admin_email": f"owner@{name.lower()}.example.com",
                                            "admin_name": "Owner", "password": PW})
    assert r.status_code == 201, r.text
    out = r.json()
    out["h"] = H(out["access_token"])
    out["email"] = f"owner@{name.lower()}.example.com"
    return out


def rows(session_factory, model, *where):
    async def _q():
        async with session_factory() as db:
            return list((await db.execute(select(model).where(*where))).scalars().all())
    return run(_q())


def exec_sql(session_factory, stmt):
    async def _go():
        async with session_factory() as db:
            await db.execute(stmt)
            await db.commit()
    run(_go())


def with_db(session_factory, fn):
    async def _go():
        async with session_factory() as db:
            return await fn(db)
    return run(_go())


def add_member(session_factory, org_id: str, email: str, role: str = "admin") -> str:
    from app.api.auth import _pwd_ctx
    from app.models.org import UserORM

    async def _go(db):
        user = UserORM(organization_id=org_id, name="Member", email=email, role=role, is_active=True,
                       password_hash=_pwd_ctx.hash(PW))
        db.add(user)
        await db.commit()
        return user.id
    return with_db(session_factory, _go)


def audits(session_factory, action: str | None = None, outcome: str | None = None):
    from app.models.platform_admin import PlatformAuditLogORM as A

    where = []
    if action:
        where.append(A.action == action)
    if outcome:
        where.append(A.outcome == outcome)
    return rows(session_factory, A, *where)


@pytest.fixture()
def notices(monkeypatch):
    """Capture platform notice emails (sent after commit)."""
    sent: list[dict] = []

    def fake(to, subject, paragraphs, link=None):
        sent.append({"to": to, "subject": subject, "text": " ".join(paragraphs), "link": link})
        return True

    monkeypatch.setattr("app.services.email_sender.send_platform_notice_email", fake)
    return sent


# ══════════════════════════════════════════════════════════════════════════════
# Stage 2 — roles and permissions
# ══════════════════════════════════════════════════════════════════════════════

ELEVATED = {
    ("POST", f"{API}/companies/{{company_id}}/suspend"),
    ("POST", f"{API}/companies/{{company_id}}/restore"),
    ("POST", f"{API}/companies/{{company_id}}/users/{{user_id}}/recover-admin"),
    ("POST", f"{API}/companies/{{company_id}}/owner"),
    ("POST", f"{API}/companies/{{company_id}}/closure/schedule"),
    ("POST", f"{API}/companies/{{company_id}}/closure/cancel"),
    ("POST", f"{API}/companies/{{company_id}}/closure/finalize-now"),
    ("POST", f"{API}/admins/invite"),
    ("PATCH", f"{API}/admins/{{admin_id}}/role"),
    ("POST", f"{API}/admins/{{admin_id}}/deactivate"),
    ("POST", f"{API}/admins/{{admin_id}}/reactivate"),
    ("GET", f"{API}/audit/export"),
}


def test_every_platform_route_declares_a_permission():
    # FastAPI 0.138 wraps included routers, so walk the platform router itself (its route paths
    # carry the /platform-admin/api prefix).
    from app.api.platform_admin import PUBLIC_ROUTES, router

    seen = 0
    for route in router.routes:
        path = getattr(route, "path", "")
        if not path.startswith(API):
            continue
        for method in route.methods:
            seen += 1
            if (method, path) in PUBLIC_ROUTES:
                continue
            markers = [d.call for d in route.dependant.dependencies if hasattr(d.call, "__platform_permission__")]
            assert markers, f"{method} {path} declares no platform permission"
            if (method, path) in ELEVATED:
                assert markers[0].__platform_elevated__, f"{method} {path} must require step-up"
    assert seen > 40


def test_role_matrix_and_refusals_are_audited(client, session_factory):
    from app.core.platform_rbac import ROLE_PERMISSIONS, PlatformPermission as P

    assert ROLE_PERMISSIONS["readonly"] < ROLE_PERMISSIONS["support"] < ROLE_PERMISSIONS["operator"] \
        < ROLE_PERMISSIONS["superadmin"]
    company = signup(client, "Matrix")
    cid = company["organization_id"]
    platform_headers(client)  # first admin = superadmin
    ro = role_headers(client, session_factory, "readonly")
    sup = role_headers(client, session_factory, "support")
    op = role_headers(client, session_factory, "operator")

    assert client.get(f"{API}/overview", headers=ro).status_code == 200
    assert client.get(f"{API}/companies/{cid}", headers=ro).status_code == 200
    r = client.get(f"{API}/users", headers=ro)
    assert r.status_code == 403 and code(r) == "platform_forbidden" and r.json()["detail"]["permission"] == P.USERS_READ
    assert client.get(f"{API}/users", headers=sup).status_code == 200
    why = {"reason": "abuse report verified", "customer_message": "Your account is under review."}
    assert code(client.post(f"{API}/companies/{cid}/suspend", json=why, headers=sup)) == "platform_forbidden"
    assert client.post(f"{API}/companies/{cid}/suspend", json=why, headers=op).status_code == 200
    assert code(client.get(f"{API}/admins", headers=op)) == "platform_forbidden"
    assert code(client.get(f"{API}/audit", headers=op)) == "platform_forbidden"

    refused = audits(session_factory, "permission.denied", "refused")
    assert len(refused) == 4 and all(e.after_state["error_code"].startswith("platform_forbidden:") for e in refused)


def test_readonly_sees_masked_emails_support_sees_them_audited(client, session_factory):
    company = signup(client, "Masked")
    cid = company["organization_id"]
    platform_headers(client)
    ro = role_headers(client, session_factory, "readonly")
    sup = role_headers(client, session_factory, "support")
    admins = client.get(f"{API}/companies/{cid}", headers=ro).json()["admins"]
    assert admins[0]["email"] == "o***@masked.example.com"
    assert not audits(session_factory, "read.company_users")
    admins = client.get(f"{API}/companies/{cid}", headers=sup).json()["admins"]
    assert admins[0]["email"] == "owner@masked.example.com"
    assert len(audits(session_factory, "read.company_users")) == 1


def test_platform_never_returns_customer_content(client, session_factory):
    company = signup(client, "Content")
    cid = company["organization_id"]
    secret_text = "SECRET-CUSTOMER-BODY-4242"
    r = client.post("/tickets", json={"title": "Help", "message": secret_text}, headers=company["h"])
    assert r.status_code == 201, r.text
    h = platform_headers(client)
    for path in (f"/companies/{cid}", f"/companies/{cid}/requests", f"/companies/{cid}/api-keys",
                 f"/users?company_id={cid}", "/overview", "/companies", "/audit"):
        resp = client.get(API + path, headers=h)
        assert resp.status_code == 200, path
        assert secret_text not in resp.text and "password_hash" not in resp.text


# ══════════════════════════════════════════════════════════════════════════════
# Stage 3 — login, lockout, sessions
# ══════════════════════════════════════════════════════════════════════════════

def test_login_is_generic_normalised_and_audited(client, session_factory):
    assert bootstrap(client).status_code == 201
    unknown = client.post(f"{API}/auth/login", json={"email": "nobody@relay.ai", "password": PASSWORD})
    wrong = client.post(f"{API}/auth/login", json={"email": SUPER_EMAIL, "password": "wrong-password!"})
    assert unknown.status_code == wrong.status_code == 401
    assert unknown.json()["detail"]["message"] == wrong.json()["detail"]["message"]
    assert code(unknown) == code(wrong) == "invalid_credentials"
    ok = client.post(f"{API}/auth/login", json={"email": "  OPS@Relay.AI ", "password": PASSWORD})
    assert ok.status_code == 200 and ok.json()["role"] == "superadmin"

    failed = audits(session_factory, "login.failed", "refused")
    assert len(failed) == 2
    anonymous = [e for e in failed if e.actor_admin_id is None][0]
    assert "nobody" not in json.dumps(anonymous.after_state) and anonymous.after_state["email_fingerprint"]
    assert len(audits(session_factory, "login.success")) == 1


def test_lockout_after_ten_failures(client):
    assert bootstrap(client).status_code == 201
    for i in range(9):
        assert client.post(f"{API}/auth/login", json={"email": SUPER_EMAIL, "password": f"bad-{i}"}).status_code == 401
    r = client.post(f"{API}/auth/login", json={"email": SUPER_EMAIL, "password": "bad-9"})
    assert r.status_code == 429 and code(r) == "too_many_attempts" and int(r.headers["Retry-After"]) > 0
    r = client.post(f"{API}/auth/login", json={"email": SUPER_EMAIL, "password": PASSWORD})
    assert r.status_code == 429  # even the right password while locked


def test_logout_role_change_and_deactivation_end_sessions(client, session_factory):
    h = platform_headers(client)
    session_only = {"Authorization": h["Authorization"]}
    op_id = create_platform_admin(session_factory, "op@relay.ai", "operator")
    op = session_headers(client, "op@relay.ai")
    assert client.get(f"{API}/overview", headers=op).status_code == 200

    r = client.patch(f"{API}/admins/{op_id}/role", json={"role": "support", "reason": "moving to support team"},
                     headers=h)
    assert r.status_code == 200 and r.json()["role"] == "support"
    assert code(client.get(f"{API}/overview", headers=op)) == "platform_session_invalid"

    op = session_headers(client, "op@relay.ai")
    r = client.post(f"{API}/admins/{op_id}/deactivate", json={"reason": "left the company"}, headers=h)
    assert r.status_code == 200 and r.json()["is_active"] is False
    assert client.get(f"{API}/overview", headers=op).status_code == 401
    assert client.post(f"{API}/auth/login", json={"email": "op@relay.ai", "password": PASSWORD}).status_code == 401

    assert client.post(f"{API}/auth/logout", headers=session_only).status_code == 200
    assert code(client.get(f"{API}/auth/me", headers=session_only)) == "platform_session_invalid"


def test_password_change_policy_and_session_rotation(client):
    h = platform_headers(client, elevated=False)
    r = client.post(f"{API}/auth/password", json={"current_password": PASSWORD, "new_password": "short"}, headers=h)
    assert r.status_code == 422 and code(r) == "weak_password"
    r = client.post(f"{API}/auth/password", json={"current_password": "nope-nope-nope", "new_password": "x" * 14},
                    headers=h)
    assert r.status_code == 401
    r = client.post(f"{API}/auth/password", json={"current_password": PASSWORD,
                                                  "new_password": "A-much-longer-pass1"}, headers=h)
    assert r.status_code == 200
    assert client.get(f"{API}/auth/me", headers=h).status_code == 401  # old session ended
    assert client.get(f"{API}/auth/me", headers=H(r.json()["access_token"])).status_code == 200
    assert login(client, SUPER_EMAIL, "A-much-longer-pass1")["access_token"]


# ══════════════════════════════════════════════════════════════════════════════
# Stage 3 — MFA and step-up
# ══════════════════════════════════════════════════════════════════════════════

def test_mfa_enrollment_verify_replay_and_recovery_codes(client, session_factory, monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "PLATFORM_ADMIN_MFA_REQUIRED", True, raising=False)
    assert bootstrap(client).status_code == 201
    r = client.post(f"{API}/auth/login", json={"email": SUPER_EMAIL, "password": PASSWORD})
    assert r.status_code == 200 and r.json()["mfa_enrollment_required"] is True and "access_token" not in r.json()
    mfa_token = r.json()["mfa_token"]
    enroll = client.post(f"{API}/auth/mfa/enroll", json={"mfa_token": mfa_token}).json()
    assert enroll["otpauth_uri"].startswith("otpauth://totp/")
    totp = pyotp.TOTP(enroll["secret"])
    assert code(client.post(f"{API}/auth/mfa/confirm", json={"mfa_token": mfa_token, "code": "000000"})) in (
        "mfa_invalid",)
    r = client.post(f"{API}/auth/mfa/confirm", json={"mfa_token": mfa_token, "code": totp.now()})
    assert r.status_code == 200, r.text
    codes = r.json()["recovery_codes"]
    assert len(codes) == 10 and r.json()["access_token"]
    from app.models.platform_admin import PlatformAdminORM
    admin = rows(session_factory, PlatformAdminORM)[0]
    assert enroll["secret"] not in (admin.mfa_secret_encrypted or "") and codes[0] not in json.dumps(
        admin.recovery_code_hashes)

    # Login now needs the second factor.
    r = client.post(f"{API}/auth/login", json={"email": SUPER_EMAIL, "password": PASSWORD})
    assert r.json()["mfa_required"] is True
    next_code = totp.at(time.time() + 30)
    ok = client.post(f"{API}/auth/mfa/verify", json={"mfa_token": r.json()["mfa_token"], "code": next_code})
    assert ok.status_code == 200
    # The same code is accepted once (replay protection).
    r = client.post(f"{API}/auth/login", json={"email": SUPER_EMAIL, "password": PASSWORD})
    replay = client.post(f"{API}/auth/mfa/verify", json={"mfa_token": r.json()["mfa_token"], "code": next_code})
    assert replay.status_code == 401 and code(replay) == "mfa_invalid"
    # A recovery code works once.
    r = client.post(f"{API}/auth/login", json={"email": SUPER_EMAIL, "password": PASSWORD})
    assert client.post(f"{API}/auth/mfa/verify", json={"mfa_token": r.json()["mfa_token"],
                                                       "code": codes[0]}).status_code == 200
    r = client.post(f"{API}/auth/login", json={"email": SUPER_EMAIL, "password": PASSWORD})
    assert client.post(f"{API}/auth/mfa/verify", json={"mfa_token": r.json()["mfa_token"],
                                                       "code": codes[0]}).status_code == 401
    assert audits(session_factory, "mfa.enrolled") and audits(session_factory, "mfa.recovery_code_used")
    # An mfa_token is not a session.
    assert client.get(f"{API}/overview", headers=H(mfa_token)).status_code == 401


def test_step_up_required_for_sensitive_actions(client, session_factory):
    company = signup(client, "StepUp")
    cid = company["organization_id"]
    h = platform_headers(client, elevated=False)
    why = {"reason": "abuse report verified", "customer_message": "Your account is under review."}
    r = client.post(f"{API}/companies/{cid}/suspend", json=why, headers=h)
    assert r.status_code == 401 and code(r) == "reauth_required"
    assert audits(session_factory, "reauth.missing", "refused")
    # Another admin's step-up token does not count.
    other = role_headers(client, session_factory, "operator", "other@relay.ai")
    r = client.post(f"{API}/companies/{cid}/suspend", json=why,
                    headers={**h, "X-Platform-Reauth": other["X-Platform-Reauth"]})
    assert code(r) == "reauth_required"
    bad = client.post(f"{API}/auth/reauth", json={"password": "wrong-password"}, headers=h)
    assert bad.status_code == 401
    assert client.post(f"{API}/companies/{cid}/suspend", json=why, headers=reauth_headers(client, h)).status_code == 200


# ══════════════════════════════════════════════════════════════════════════════
# Stage 3 — admin management and approvals
# ══════════════════════════════════════════════════════════════════════════════

def test_invite_accept_and_self_protection(client, session_factory, notices):
    h = platform_headers(client)
    r = client.post(f"{API}/admins/invite", json={"email": "New@Relay.ai", "name": "New", "role": "support",
                                                  "reason": "new support hire"}, headers=h)
    assert r.status_code == 201, r.text
    mail = [n for n in notices if n["to"] == "new@relay.ai"][0]
    token = mail["link"][0].split("token=")[1]
    from app.models.platform_admin import PlatformAdminInvitationORM
    assert rows(session_factory, PlatformAdminInvitationORM)[0].token_hash != token
    assert code(client.post(f"{API}/admins/accept", json={"token": token, "password": "short"})) == "weak_password"
    r = client.post(f"{API}/admins/accept", json={"token": token, "password": "Support-pass-123"})
    assert r.status_code == 201 and r.json()["role"] == "support"
    assert code(client.post(f"{API}/admins/accept", json={"token": token, "password": "Support-pass-123"})) == \
        "invitation_invalid"
    assert login(client, "new@relay.ai", "Support-pass-123")["role"] == "support"

    me = client.get(f"{API}/auth/me", headers=h).json()["admin_id"]
    r = client.post(f"{API}/admins/{me}/deactivate", json={"reason": "trying to leave"}, headers=h)
    assert r.status_code == 409 and code(r) == "cannot_change_self"
    r = client.patch(f"{API}/admins/{me}/role", json={"role": "readonly", "reason": "trying to demote"}, headers=h)
    assert code(r) == "cannot_change_self"


def test_last_superadmin_is_protected(client, session_factory):
    from app.core.platform_rbac import PlatformRuleError
    from app.services import platform_admin_service as svc

    platform_headers(client)

    async def _go(db):
        only = (await svc.active_superadmins(db))[0]
        with pytest.raises(PlatformRuleError) as exc:
            await svc.guard_superadmin_removal(db, only)
        return exc.value.code
    assert with_db(session_factory, _go) == "last_superadmin"


def test_granting_superadmin_needs_another_superadmin(client, session_factory, notices):
    h = platform_headers(client)
    b_id = create_platform_admin(session_factory, "b@relay.ai", "superadmin")
    hb = role_headers(client, session_factory, "superadmin", "b2@relay.ai") if False else reauth_headers(
        client, session_headers(client, "b@relay.ai"))
    op_id = create_platform_admin(session_factory, "op@relay.ai", "operator")

    r = client.patch(f"{API}/admins/{op_id}/role", json={"role": "superadmin", "reason": "promotion approved"},
                     headers=h)
    assert r.status_code == 200 and r.json()["approval"]["status"] == "pending"
    approval_id = r.json()["approval"]["id"]
    assert any(n["to"] == "b@relay.ai" for n in notices)  # the other superadmin is told
    r = client.post(f"{API}/approvals/{approval_id}/approve", headers=h)
    assert r.status_code == 409 and code(r) == "approval_self"
    r = client.post(f"{API}/approvals/{approval_id}/approve", headers=hb)
    assert r.status_code == 200 and r.json()["status"] == "executed"
    from app.models.platform_admin import PlatformAdminORM
    assert rows(session_factory, PlatformAdminORM, PlatformAdminORM.id == op_id)[0].role == "superadmin"
    assert code(client.post(f"{API}/approvals/{approval_id}/approve", headers=hb)) == "approval_not_pending"
    assert b_id


def test_approval_expires_and_single_superadmin_delay(client, session_factory, notices):
    from app.models.base import utc_now
    from app.services import platform_admin_service as svc

    h = platform_headers(client)
    op_id = create_platform_admin(session_factory, "op@relay.ai", "operator")
    r = client.patch(f"{API}/admins/{op_id}/role", json={"role": "superadmin", "reason": "promotion approved"},
                     headers=h)
    approval = r.json()["approval"]
    assert approval["mode"] == "delay" and approval["status"] == "scheduled"
    assert any(n["to"] == SUPER_EMAIL for n in notices)
    assert with_db(session_factory, lambda db: svc.run_due_approvals(db))["executed"] == 0
    later = utc_now() + timedelta(hours=25)
    assert with_db(session_factory, lambda db: svc.run_due_approvals(db, now=later))["executed"] == 1
    from app.models.platform_admin import PlatformAdminORM
    assert rows(session_factory, PlatformAdminORM, PlatformAdminORM.id == op_id)[0].role == "superadmin"

    # Two superadmins now: a new request is pending and expires after 24 h.
    sup_id = create_platform_admin(session_factory, "s@relay.ai", "support")
    r = client.patch(f"{API}/admins/{sup_id}/role", json={"role": "superadmin", "reason": "promotion approved"},
                     headers=h)
    assert r.json()["approval"]["status"] == "pending"
    assert with_db(session_factory, lambda db: svc.run_due_approvals(db, now=later + timedelta(hours=1)))["expired"] == 1
    hb = reauth_headers(client, session_headers(client, "op@relay.ai"))
    assert code(client.post(f"{API}/approvals/{r.json()['approval']['id']}/approve", headers=hb)) == \
        "approval_not_pending"


def test_scheduled_action_can_be_canceled(client, session_factory):
    from app.models.base import utc_now
    from app.services import platform_admin_service as svc

    h = platform_headers(client)
    op_id = create_platform_admin(session_factory, "op@relay.ai", "operator")
    approval_id = client.patch(f"{API}/admins/{op_id}/role", json={"role": "superadmin", "reason": "promotion"
                                                                   " approved"}, headers=h).json()["approval"]["id"]
    r = client.post(f"{API}/approvals/{approval_id}/cancel", json={"reason": "changed our mind"}, headers=h)
    assert r.status_code == 200 and r.json()["status"] == "canceled"
    later = utc_now() + timedelta(hours=25)
    assert with_db(session_factory, lambda db: svc.run_due_approvals(db, now=later))["executed"] == 0


# ══════════════════════════════════════════════════════════════════════════════
# Stage 4 — bootstrap and CLI
# ══════════════════════════════════════════════════════════════════════════════

def test_bootstrap_rules(client, session_factory, monkeypatch):
    from app.core.config import settings

    body = {"email": SUPER_EMAIL, "name": "Op", "password": PASSWORD}
    monkeypatch.setattr(settings, "PLATFORM_ADMIN_BOOTSTRAP", "too-short")
    assert client.post(f"{API}/bootstrap", json={**body, "bootstrap_secret": "too-short"}).status_code == 404
    monkeypatch.setattr(settings, "PLATFORM_ADMIN_BOOTSTRAP", "")
    assert client.post(f"{API}/bootstrap", json={**body, "bootstrap_secret": ""}).status_code == 404
    monkeypatch.setattr(settings, "PLATFORM_ADMIN_BOOTSTRAP", BOOTSTRAP_SECRET)
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    assert client.post(f"{API}/bootstrap", json={**body, "bootstrap_secret": BOOTSTRAP_SECRET}).status_code == 404
    monkeypatch.setattr(settings, "ENVIRONMENT", "test")
    r = client.post(f"{API}/bootstrap", json={**body, "bootstrap_secret": BOOTSTRAP_SECRET + "x"})
    assert r.status_code == 403 and audits(session_factory, "bootstrap.refused", "refused")
    r = client.post(f"{API}/bootstrap", json={**body, "password": "short", "bootstrap_secret": BOOTSTRAP_SECRET})
    assert code(r) == "weak_password"
    r = client.post(f"{API}/bootstrap", json={**body, "bootstrap_secret": BOOTSTRAP_SECRET})
    assert r.status_code == 201 and r.json()["role"] == "superadmin" and "access_token" not in r.json()
    r = client.post(f"{API}/bootstrap", json={**body, "email": "x@relay.ai", "bootstrap_secret": BOOTSTRAP_SECRET})
    assert r.status_code == 409 and code(r) == "already_bootstrapped"
    assert audits(session_factory, "admin.bootstrapped")


def test_production_refuses_bootstrap_secret(monkeypatch):
    from app import main
    from app.core.config import settings

    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    monkeypatch.setattr(settings, "JWT_SECRET", "a-real-production-secret-of-length-40!!")
    monkeypatch.setattr(settings, "PLATFORM_ADMIN_SECRET", "another-real-production-secret-40chars!")
    monkeypatch.setattr(settings, "QDRANT_URL", "http://qdrant:6333")
    monkeypatch.setattr(settings, "REDIS_URL", "redis://redis:6379/0")
    monkeypatch.setattr(settings, "PLATFORM_ADMIN_BOOTSTRAP", BOOTSTRAP_SECRET)
    with pytest.raises(RuntimeError) as exc:
        main._assert_production_secrets()
    assert "PLATFORM_ADMIN_BOOTSTRAP" in str(exc.value)


def test_cli_creates_admin_from_stdin_never_argv(session_factory, monkeypatch, capsys):
    from app import cli
    import app.db.database as database

    monkeypatch.setattr(database, "SessionLocal", session_factory)
    with pytest.raises(SystemExit):
        cli.main(["platform-admin", "create", "--email", "c@relay.ai", "--name", "C", "--password", "x"])
    monkeypatch.setattr("sys.stdin", io.StringIO("short\n"))
    assert cli.main(["platform-admin", "create", "--email", "c@relay.ai", "--name", "C"]) == 1
    monkeypatch.setattr("sys.stdin", io.StringIO("Cli-password-123\n"))
    assert cli.main(["platform-admin", "create", "--email", "C@Relay.ai", "--name", "C", "--role", "support"]) == 0
    from app.models.platform_admin import PlatformAdminORM
    admin = rows(session_factory, PlatformAdminORM)[0]
    assert admin.email == "c@relay.ai" and admin.role == "support"
    assert audits(session_factory, "admin.created_cli")


# ══════════════════════════════════════════════════════════════════════════════
# Stage 5 — audit
# ══════════════════════════════════════════════════════════════════════════════

def test_audit_is_append_only_in_the_orm(client, session_factory):
    from app.core.platform_rbac import PlatformRuleError
    from app.models.platform_admin import PlatformAuditLogORM as A
    from sqlalchemy import delete

    platform_headers(client)

    async def _edit(db):
        entry = (await db.execute(select(A).limit(1))).scalar_one()
        entry.reason = "rewritten"
        with pytest.raises(PlatformRuleError):
            await db.commit()
        await db.rollback()
        with pytest.raises(PlatformRuleError):
            await db.execute(delete(A))
        with pytest.raises(PlatformRuleError):
            await db.execute(update(A).values(reason="x"))
        return True
    assert with_db(session_factory, _edit)


def test_refused_and_failed_outcomes_survive_rollback(client, session_factory):
    company = signup(client, "Outcome")
    cid = company["organization_id"]
    h = platform_headers(client)
    why = {"reason": "restoring a company", "customer_message": "Back soon, thanks for waiting."}
    r = client.post(f"{API}/companies/{cid}/restore", json={"reason": "restoring a company"}, headers=h)
    assert r.status_code == 409 and code(r) == "invalid_status_transition"
    refused = audits(session_factory, "company.restore", "refused")
    assert refused and refused[0].after_state["error_code"] == "invalid_status_transition"
    assert refused[0].ip and refused[0].user_agent and refused[0].request_id
    assert client.post(f"{API}/companies/{cid}/suspend", json=why, headers=h).status_code == 200
    entry = audits(session_factory, "company.suspend", "success")[0]
    assert entry.before_state["status"] == "active" and entry.after_state["status"] == "suspended"


def test_reason_length_is_enforced(client):
    company = signup(client, "Reasons")
    h = platform_headers(client)
    r = client.post(f"{API}/companies/{company['organization_id']}/limits",
                    json={"limits": {"max_members": 5}, "reason": "short"}, headers=h)
    assert r.status_code == 422 and code(r) == "validation_error"
    r = client.post(f"{API}/companies/{company['organization_id']}/limits",
                    json={"limits": {"max_members": 5}, "reason": "x" * 501}, headers=h)
    assert r.status_code == 422


def test_audit_filters_and_export(client, session_factory):
    company = signup(client, "Export")
    cid = company["organization_id"]
    h = platform_headers(client)
    client.post(f"{API}/companies/{cid}/restore", json={"reason": "nothing to restore"}, headers=h)
    items = client.get(f"{API}/audit?outcome=refused", headers=h).json()["items"]
    assert items and all(i["outcome"] == "refused" for i in items)
    assert client.get(f"{API}/audit?outcome=bogus", headers=h).status_code == 422
    by_target = client.get(f"{API}/audit?target_type=organization&target_id={cid}", headers=h).json()["items"]
    assert by_target and all(i["target_id"] == cid for i in by_target)

    now = datetime.utcnow()
    params = {"from": (now - timedelta(days=1)).isoformat(), "to": (now + timedelta(days=1)).isoformat()}
    session_only = {"Authorization": h["Authorization"]}
    assert code(client.get(f"{API}/audit/export", params=params, headers=session_only)) == "reauth_required"
    r = client.get(f"{API}/audit/export", params=params, headers=h)
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/x-ndjson")
    lines = [json.loads(line) for line in r.text.splitlines()]
    assert lines and {"action", "outcome", "created_at"} <= set(lines[0])
    assert audits(session_factory, "audit.exported", "success")[0].after_state["rows"] == len(lines)
    too_long = {"from": (now - timedelta(days=400)).isoformat(), "to": now.isoformat()}
    assert code(client.get(f"{API}/audit/export", params=too_long, headers=h)) == "invalid_range"
    # readonly / operator can't read or export
    op = role_headers(client, session_factory, "operator")
    assert client.get(f"{API}/audit/export", params=params, headers=op).status_code == 403


def test_audit_retention_respects_legal_hold(client, session_factory):
    from app.models.audit import AuditLogORM
    from app.models.base import utc_now
    from app.models.org import OrganizationORM
    from app.models.platform_admin import PlatformAuditLogORM as A
    from app.services import platform_admin_service as svc

    held = signup(client, "Held")
    free = signup(client, "Free")
    platform_headers(client)
    old = utc_now() - timedelta(days=800)

    async def _seed(db):
        db.add(AuditLogORM(organization_id=held["organization_id"], actor_type="system", action="x.old",
                           resource_type="t", resource_id="1", created_at=old))
        db.add(AuditLogORM(organization_id=free["organization_id"], actor_type="system", action="x.old",
                           resource_type="t", resource_id="1", created_at=old))
        svc.stage_audit(db, None, action="old.entry", target_type="t", target_id="1").created_at = old
        await db.commit()
    with_db(session_factory, _seed)
    exec_sql(session_factory, update(OrganizationORM).where(OrganizationORM.id == held["organization_id"])
             .values(legal_hold=True))
    out = with_db(session_factory, lambda db: svc.purge_old_audit(db))
    assert out == {"platform_audit_deleted": 1, "company_audit_deleted": 1}
    assert rows(session_factory, AuditLogORM, AuditLogORM.action == "x.old")[0].organization_id == held["organization_id"]
    assert not rows(session_factory, A, A.action == "old.entry")


# ══════════════════════════════════════════════════════════════════════════════
# Stage 6 — suspension
# ══════════════════════════════════════════════════════════════════════════════

def test_suspension_effects_and_restore(client, session_factory, notices):
    from app.models.ai import AIRunORM
    from app.models.email import EmailIntegrationORM, EmailMessageORM
    from app.services import email_service

    company = signup(client, "Susp")
    cid = company["organization_id"]
    member_id = add_member(session_factory, cid, "agent@susp.example.com", role="developer")
    key = client.post("/api-keys", json={"name": "k", "scopes": ["tickets:read", "tickets:write"]},
                      headers=company["h"]).json()["key"]
    widget = client.post("/settings/widget", json={"name": "Site"}, headers=company["h"]).json()["key"]
    ticket = client.post("/tickets", json={"title": "t", "message": "m"}, headers=company["h"]).json()

    async def _queue_run(db):
        db.add(AIRunORM(organization_id=cid, ticket_id=ticket["id"], status="queued"))
        integration = EmailIntegrationORM(organization_id=cid, provider="gmail", email_address="support@susp.io",
                                          access_token_encrypted="x", refresh_token_encrypted="x")
        db.add(integration)
        await db.commit()
        return integration.id
    integration_id = with_db(session_factory, _queue_run)

    h = platform_headers(client)
    message = "Your account is paused pending a billing review."
    r = client.post(f"{API}/companies/{cid}/suspend",
                    json={"reason": "internal: chargeback fraud ring", "customer_message": message}, headers=h)
    assert r.status_code == 200 and r.json()["suspended_customer_message"] == message
    mails = [n for n in notices if n["to"] == company["email"]]
    assert mails and message in mails[0]["text"] and "chargeback" not in mails[0]["text"]

    # Portal: members refused with the customer message; the owner keeps a restricted view.
    r = client.post("/auth/login", json={"email": "agent@susp.example.com", "password": PW})
    assert r.status_code == 403 and r.json()["detail"]["customer_message"] == message
    owner = client.post("/auth/login", json={"email": company["email"], "password": PW})
    assert owner.status_code == 200
    oh = H(owner.json()["access_token"])
    assert client.get("/organizations/current", headers=oh).json()["customer_message"] == message
    assert client.get("/tickets", headers=oh).status_code == 403
    # /v1, widget: refused; keys kept.
    r = client.get(f"/v1/tickets/{ticket['id']}", headers={"X-API-Key": key})
    assert r.status_code == 403 and code(r) == "organization_suspended"
    r = client.post("/widget/tickets", json={"name": "N", "email": "n@x.example.com", "message": "hi"},
                    headers={"X-Widget-Key": widget})
    assert r.status_code == 503 and code(r) == "support_unavailable"
    # AI: the queued run was canceled. Replies: nothing sent.
    run_row = rows(session_factory, AIRunORM, AIRunORM.organization_id == cid)[0]
    assert run_row.status == "failed" and run_row.error == "organization_inactive"
    exec_sql(session_factory, update(__import__("app.models.ticket", fromlist=["TicketORM"]).TicketORM)
             .values(source="email_gmail"))
    assert with_db(session_factory, lambda db: email_service.send_reply(db, ticket["id"], "hello")) is False
    # Inbound mail is held, not turned into a ticket.

    async def _ingest(db):
        integration = await db.get(EmailIntegrationORM, integration_id)
        return await email_service.ingest_inbound_email(
            db, integration, provider="email_gmail", message_id="m-1", thread_id="th-1",
            from_email="customer@x.example.com", from_name="C", subject="Help", body="Please help")
    assert with_db(session_factory, _ingest) is False
    held = rows(session_factory, EmailMessageORM, EmailMessageORM.provider_message_id == "m-1")[0]
    assert held.inbound_status == "org_suspended" and held.ticket_id is None

    r = client.post(f"{API}/companies/{cid}/restore", json={"reason": "billing review done"}, headers=h)
    assert r.status_code == 200 and r.json()["status"] == "active" and r.json()["held_emails"]["released"] == 1
    held = rows(session_factory, EmailMessageORM, EmailMessageORM.provider_message_id == "m-1")[0]
    assert held.inbound_status is None and held.ticket_id
    assert client.get(f"/v1/tickets/{ticket['id']}", headers={"X-API-Key": key}).status_code == 200
    assert client.post("/auth/login", json={"email": "agent@susp.example.com", "password": PW}).status_code == 200
    assert any(n["subject"].startswith("Your RelayAI account has been restored") for n in notices)
    assert member_id


# ══════════════════════════════════════════════════════════════════════════════
# Stage 6 — closure and export
# ══════════════════════════════════════════════════════════════════════════════

def test_closure_schedule_cancel_and_legal_hold(client, session_factory, notices):
    from app.models.base import utc_now
    from app.services import organization_lifecycle_service as lifecycle

    company = signup(client, "Closing")
    cid = company["organization_id"]
    h = platform_headers(client)
    r = client.post(f"{API}/companies/{cid}/closure/schedule", json={"reason": "contract terminated"}, headers=h)
    assert r.status_code == 200 and r.json()["status"] == "closing"
    when = datetime.fromisoformat(r.json()["closure_scheduled_for"])
    assert timedelta(days=29) < when - utc_now() <= timedelta(days=30)
    assert any("scheduled to close" in n["subject"] for n in notices)
    r = client.post(f"{API}/companies/{cid}/closure/cancel", json={"reason": "customer renewed"}, headers=h)
    assert r.json()["status"] == "suspended" and r.json()["closure_scheduled_for"] is None
    client.post(f"{API}/companies/{cid}/closure/schedule", json={"reason": "contract terminated"}, headers=h)

    r = client.post(f"{API}/companies/{cid}/legal-hold", json={"legal_hold": True, "reason": "court order 12"},
                    headers=h)
    assert r.json()["legal_hold"] is True
    later = utc_now() + timedelta(days=31)
    assert with_db(session_factory, lambda db: lifecycle.finalize_due_closures(db, now=later))["finalized"] == 0
    r = client.post(f"{API}/companies/{cid}/closure/finalize-now", json={"reason": "customer asked twice"}, headers=h)
    assert r.status_code == 409 and code(r) == "legal_hold"
    client.post(f"{API}/companies/{cid}/legal-hold", json={"legal_hold": False, "reason": "court order lifted"},
                headers=h)
    assert with_db(session_factory, lambda db: lifecycle.finalize_due_closures(db, now=later))["finalized"] == 1


def test_final_closure_effects_are_complete_and_idempotent(client, session_factory):
    from app.models.api_key import ApiKeyORM
    from app.models.base import utc_now
    from app.models.customer import CustomerORM
    from app.models.org import OrganizationORM, UserORM
    from app.models.ticket import TicketMessageORM, TicketORM
    from app.models.usage import UsageRecordORM
    from app.services import organization_lifecycle_service as lifecycle

    company = signup(client, "Final")
    cid = company["organization_id"]
    client.post("/api-keys", json={"name": "k", "scopes": ["tickets:read"]}, headers=company["h"])
    client.post("/tickets", json={"title": "t", "message": "m"}, headers=company["h"])
    client.post("/customers", json={"email": "c@final.example.com", "name": "C"}, headers=company["h"])
    keep = signup(client, "Keep")
    client.post("/tickets", json={"title": "t", "message": "m"}, headers=keep["h"])
    h = platform_headers(client)
    client.post(f"{API}/companies/{cid}/closure/schedule", json={"reason": "contract terminated"}, headers=h)

    counts = with_db(session_factory, lambda db: lifecycle.finalize_closure(db, cid, actor_admin_id=None))
    assert counts["tickets_deleted"] == 1 and counts["users_removed"] == 1 and counts["api_keys_revoked"] == 1
    org = rows(session_factory, OrganizationORM, OrganizationORM.id == cid)[0]
    assert org.status == "closed" and org.name == f"Closed organization {cid}" and org.closed_at
    assert not rows(session_factory, TicketORM, TicketORM.organization_id == cid)
    assert rows(session_factory, TicketORM, TicketORM.organization_id == keep["organization_id"])
    assert not rows(session_factory, TicketMessageORM, TicketMessageORM.ticket_id.in_(
        select(TicketORM.id).where(TicketORM.organization_id == cid)))
    user = rows(session_factory, UserORM, UserORM.organization_id == cid)[0]
    assert user.email.endswith("@removed.invalid") and user.password_hash is None and not user.is_active
    assert all(c.status == "erased" for c in rows(session_factory, CustomerORM, CustomerORM.organization_id == cid))
    assert all(k.revoked_at for k in rows(session_factory, ApiKeyORM, ApiKeyORM.organization_id == cid))
    assert rows(session_factory, UsageRecordORM, UsageRecordORM.organization_id == cid)  # usage kept
    assert audits(session_factory, "company.closure_finalized")
    # The email is released: it can sign up again.
    assert client.post("/organizations", json={"org_name": "Again", "admin_email": company["email"],
                                               "admin_name": "O", "password": PW}).status_code == 201
    assert with_db(session_factory, lambda db: lifecycle.finalize_closure(db, cid, actor_admin_id=None)) == \
        {"already_closed": True}
    assert client.post("/auth/login", json={"email": company["email"], "password": PW}).status_code in (200, 401)
    assert utc_now()


def test_finalize_now_needs_approval_then_runs(client, session_factory):
    from app.models.base import utc_now
    from app.models.org import OrganizationORM
    from app.services import platform_admin_service as svc

    company = signup(client, "Now")
    cid = company["organization_id"]
    h = platform_headers(client)
    r = client.post(f"{API}/companies/{cid}/closure/finalize-now", json={"reason": "customer asked twice"}, headers=h)
    assert r.status_code == 409  # not closing yet
    client.post(f"{API}/companies/{cid}/closure/schedule", json={"reason": "contract terminated"}, headers=h)
    r = client.post(f"{API}/companies/{cid}/closure/finalize-now", json={"reason": "customer asked twice"}, headers=h)
    assert r.status_code == 202 and r.json()["approval"]["mode"] == "delay"
    assert rows(session_factory, OrganizationORM, OrganizationORM.id == cid)[0].status == "closing"
    later = utc_now() + timedelta(hours=25)
    assert with_db(session_factory, lambda db: svc.run_due_approvals(db, now=later))["executed"] == 1
    assert rows(session_factory, OrganizationORM, OrganizationORM.id == cid)[0].status == "closed"


def test_owner_export_rules(client, session_factory):
    from app.models.export import OrganizationExportORM

    company = signup(client, "Exporter")
    cid = company["organization_id"]
    member = add_member(session_factory, cid, "admin2@exporter.example.com", role="admin")
    client.post("/tickets", json={"title": "Exported", "message": "body to export"}, headers=company["h"])
    other = client.post("/auth/login", json={"email": "admin2@exporter.example.com", "password": PW})
    r = client.post("/organizations/current/export", headers=H(other.json()["access_token"]))
    assert r.status_code == 403 and code(r) == "owner_required"

    r = client.post("/organizations/current/export", headers=company["h"])
    assert r.status_code == 202 and r.json()["status"] == "ready", r.text
    url = r.json()["download_url"]
    z = zipfile.ZipFile(io.BytesIO(client.get(url, headers=company["h"]).content))
    assert {"tickets.jsonl", "messages.jsonl", "members.jsonl", "customers.jsonl"} <= set(z.namelist())
    members = [json.loads(line) for line in z.read("members.jsonl").decode().splitlines()]
    assert members and all("password_hash" not in m for m in members)
    assert b"body to export" in z.read("tickets.jsonl") + z.read("messages.jsonl")
    # Tampered signature → 404; a platform admin can't download.
    assert client.get(url.replace("sig=", "sig=0"), headers=company["h"]).status_code == 404
    assert client.get(url, headers=platform_headers(client)).status_code == 401
    # One export at a time.
    exec_sql(session_factory, update(OrganizationExportORM).values(status="queued"))
    r = client.post("/organizations/current/export", headers=company["h"])
    assert r.status_code == 409 and code(r) == "export_in_progress"
    assert member


# ══════════════════════════════════════════════════════════════════════════════
# Stage 7 — recovery safeguards
# ══════════════════════════════════════════════════════════════════════════════

def test_recovery_requires_evidence_and_notifies_without_reason(client, session_factory, notices):
    from app.models.org import UserORM

    company = signup(client, "Rescue")
    cid = company["organization_id"]
    admin2 = add_member(session_factory, cid, "admin2@rescue.example.com", role="admin")
    viewer = add_member(session_factory, cid, "viewer@rescue.example.com", role="viewer")
    h = platform_headers(client)
    secret_reason = "internal ticket says owner is unreachable since June"
    base = f"{API}/companies/{cid}"

    r = client.post(f"{base}/owner", json={"user_id": admin2, "reason": secret_reason}, headers=h)
    assert r.status_code == 422  # evidence_ref
    r = client.post(f"{base}/owner", json={"user_id": admin2, "reason": "too short", "evidence_ref": "SUP-1"},
                    headers=h)
    assert r.status_code == 422  # recovery reason >= 20
    why = {"reason": secret_reason, "evidence_ref": "SUP-9001"}
    r = client.post(f"{base}/owner", json={"user_id": admin2, **why}, headers=h)
    assert r.status_code == 409 and code(r) == "owner_active"
    r = client.post(f"{base}/users/{viewer}/recover-admin", json=why, headers=h)
    assert r.status_code == 409 and code(r) == "active_admin_exists"

    # Forced reassignment: approval (single superadmin → delay); the owner is emailed at once.
    r = client.post(f"{base}/owner", json={"user_id": admin2, "force": True, **why}, headers=h)
    assert r.status_code == 200 and r.json()["approval"]["action"] == "company.force_owner_reassign"
    assert any(n["to"] == company["email"] and "Ownership change requested" in n["subject"] for n in notices)

    # Owner gone: reassignment allowed; everyone affected is told, never the reason.
    exec_sql(session_factory, update(UserORM).where(UserORM.id == company["user_id"]).values(is_active=False))
    notices.clear()
    r = client.post(f"{base}/owner", json={"user_id": admin2, **why}, headers=h)
    assert r.status_code == 200 and r.json()["owner_user_id"] == admin2
    recipients = {n["to"] for n in notices}
    assert {"admin2@rescue.example.com", company["email"]} <= recipients
    assert all(secret_reason not in n["text"] and "SUP-9001" in n["text"] for n in notices)
    entry = audits(session_factory, "company.owner_reassigned", "success")[0]
    assert entry.after_state["evidence_ref"] == "SUP-9001"


def test_recover_admin_when_no_active_admin_even_if_suspended(client, session_factory):
    from app.models.org import UserORM

    company = signup(client, "NoAdmin")
    cid = company["organization_id"]
    viewer = add_member(session_factory, cid, "viewer@noadmin.example.com", role="viewer")
    h = platform_headers(client)
    client.post(f"{API}/companies/{cid}/suspend", json={"reason": "abuse report verified",
                                                         "customer_message": "Paused while we review."}, headers=h)
    exec_sql(session_factory, update(UserORM).where(UserORM.id == company["user_id"]).values(is_active=False))
    r = client.post(f"{API}/companies/{cid}/users/{viewer}/recover-admin",
                    json={"reason": "no admin left after the owner departed", "evidence_ref": "SUP-2"}, headers=h)
    assert r.status_code == 200 and r.json()["role"] == "admin"
