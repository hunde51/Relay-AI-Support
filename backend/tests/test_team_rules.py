"""Team management business rules (doc 18).

Through the HTTP API with real signups, real invitation tokens (captured from a monkeypatched
mail sender — no real email is ever sent) and the platform-admin API. Covers the owner model,
owner-only admin rights, invitation delivery state, resend/link/revoke rules, the single plan
catalog, entitlements vs company caps, seats, reactivation, lists and retention.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from platform_support import platform_headers, platform_token  # noqa: E402  (doc 20)

PW = "Password123!"


# ── helpers ──────────────────────────────────────────────────────────────────

def H(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def code(resp) -> str | None:
    body = resp.json()
    detail = body.get("detail", body.get("error"))
    return detail.get("code") if isinstance(detail, dict) else None


def detail(resp) -> dict:
    return resp.json()["detail"]


def run(coro):
    return asyncio.run(coro)


def now_naive() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def db_rows(session_factory, model, *where):
    async def _q():
        async with session_factory() as db:
            return list((await db.execute(select(model).where(*where))).scalars().all())
    return run(_q())


def db_update(session_factory, model, row_id, **values):
    async def _u():
        async with session_factory() as db:
            row = await db.get(model, row_id)
            for k, v in values.items():
                setattr(row, k, v)
            await db.commit()
    run(_u())


def signup(client, org_name: str, email: str, name: str = "Owner") -> dict:
    r = client.post("/organizations", json={
        "org_name": org_name, "admin_email": email, "admin_name": name, "password": PW,
    })
    assert r.status_code == 201, r.text
    body = r.json()
    body["h"] = H(body["access_token"])
    return body


def login(client, email: str, password: str = PW):
    return client.post("/auth/login", json={"email": email, "password": password})


@pytest.fixture()
def outbox(monkeypatch):
    """Invitation mails (the only place a raw token goes). Delivery 'works' and is configured."""
    sent: list[dict] = []
    monkeypatch.setattr("app.api.invitations.send_invitation_email", lambda **kw: sent.append(kw) or True)
    monkeypatch.setattr("app.api.invitations.is_email_configured", lambda: True)
    return sent


@pytest.fixture()
def mails(monkeypatch):
    """Reactivation and ownership notifications."""
    sent: list[dict] = []

    def reactivated(to, org_name, actor_name, reset_link=None):
        sent.append({"kind": "reactivated", "to": to, "reset_link": reset_link})
        return True

    def ownership(to, org_name, new_owner_name, *, is_new_owner):
        sent.append({"kind": "ownership", "to": to, "is_new_owner": is_new_owner})
        return True

    monkeypatch.setattr("app.api.members.send_member_reactivated_email", reactivated)
    monkeypatch.setattr("app.api.organizations.send_ownership_changed_email", ownership)
    monkeypatch.setattr("app.services.email_sender.send_ownership_changed_email", ownership)
    return sent


@pytest.fixture()
def no_resend_throttle(monkeypatch):
    monkeypatch.setattr("app.core.team_policy.RESEND_MIN_INTERVAL", timedelta(0))


def invite(client, h, outbox, email, role="viewer"):
    r = client.post("/invitations", json={"email": email, "role": role}, headers=h)
    assert r.status_code == 201, r.text
    return r.json(), outbox[-1]["plain_token"]


def accept(client, token, name="Member"):
    return client.post("/invitations/accept", json={"token": token, "name": name, "password": PW})


def join(client, h, outbox, email, role) -> dict:
    _, raw = invite(client, h, outbox, email, role)
    r = accept(client, raw)
    assert r.status_code == 200, r.text
    body = r.json()
    body["h"] = H(body["access_token"])
    body["email"] = email
    return body




def audit(session_factory, org_id, action=None):
    from app.db.models import AuditLogORM
    where = [AuditLogORM.organization_id == org_id]
    if action:
        where.append(AuditLogORM.action == action)
    return db_rows(session_factory, AuditLogORM, *where)


@pytest.fixture()
def team(client, outbox):
    """Owner + second admin + developer (3 of the 5 starter seats)."""
    owner = signup(client, "Acme", "owner@acme.example.com")
    admin2 = join(client, owner["h"], outbox, "admin2@acme.example.com", "admin")
    dev = join(client, owner["h"], outbox, "dev@acme.example.com", "developer")
    return {"id": owner["organization_id"], "owner": owner, "admin2": admin2, "dev": dev}


# ══════════════════════════════════════════════════════════════════════════════
# Owner model
# ══════════════════════════════════════════════════════════════════════════════

def test_signup_sets_owner_and_it_is_exposed(client, team):
    cur = client.get("/organizations/current", headers=team["owner"]["h"]).json()
    assert cur["owner_user_id"] == team["owner"]["user_id"] and cur["is_owner"] is True
    assert client.get("/organizations/current", headers=team["admin2"]["h"]).json()["is_owner"] is False
    items = client.get("/members", headers=team["owner"]["h"]).json()["items"]
    owners = [m["id"] for m in items if m["is_owner"]]
    assert owners == [team["owner"]["user_id"]]


def test_owner_only_actions_refused_to_other_admins(client, team, outbox):
    h2 = team["admin2"]["h"]
    r = client.post("/organizations/current/closure-request", json={"confirmation": "acme"}, headers=h2)
    assert r.status_code == 403 and code(r) == "owner_required"
    r = client.patch("/settings/plan", json={"monthly_ticket_limit": 10}, headers=h2)
    assert r.status_code == 403 and code(r) == "owner_required"
    r = client.post("/organizations/current/transfer-ownership",
                    json={"new_owner_user_id": team["admin2"]["user_id"], "password": PW}, headers=h2)
    assert r.status_code == 403 and code(r) == "owner_required"
    # granting admin rights
    r = client.post("/invitations", json={"email": "x@acme.example.com", "role": "admin"}, headers=h2)
    assert r.status_code == 403 and code(r) == "owner_required"
    r = client.patch(f"/members/{team['dev']['user_id']}/role", json={"role": "admin"}, headers=h2)
    assert r.status_code == 403 and code(r) == "owner_required"
    # non-admin invitations and non-admin members stay with every admin
    assert client.post("/invitations", json={"email": "v@acme.example.com"}, headers=h2).status_code == 201
    r = client.patch(f"/members/{team['dev']['user_id']}/role", json={"role": "viewer"}, headers=h2)
    assert r.status_code == 200
    # developers still get the plain 403
    r = client.post("/organizations/current/closure-request", json={"confirmation": "acme"}, headers=team["dev"]["h"])
    assert r.status_code == 403 and code(r) == "forbidden"


def test_only_owner_changes_another_admin(client, team, outbox):
    third = join(client, team["owner"]["h"], outbox, "admin3@acme.example.com", "admin")
    h2, target = team["admin2"]["h"], third["user_id"]
    for method, path, kw in [
        ("patch", f"/members/{target}/role", {"json": {"role": "developer"}}),
        ("post", f"/members/{target}/deactivate", {}),
        ("delete", f"/members/{target}", {}),
    ]:
        r = getattr(client, method)(path, headers=h2, **kw)
        assert r.status_code == 403 and code(r) == "owner_required", (path, r.text)
    # a non-owner admin may step down themselves
    r = client.patch(f"/members/{team['admin2']['user_id']}/role", json={"role": "developer"}, headers=h2)
    assert r.status_code == 200
    # the owner can do all of it
    oh = team["owner"]["h"]
    assert client.post(f"/members/{target}/deactivate", headers=oh).status_code == 200
    r = client.post(f"/members/{target}/reactivate", headers=oh)
    assert r.status_code == 200, r.text
    assert client.delete(f"/members/{target}", headers=oh).status_code == 200


def test_owner_is_protected(client, team):
    oid = team["owner"]["user_id"]
    for h in (team["admin2"]["h"], team["owner"]["h"]):
        r = client.patch(f"/members/{oid}/role", json={"role": "viewer"}, headers=h)
        assert r.status_code == 409 and code(r) == "owner_protected"
    for method, path in [("post", f"/members/{oid}/deactivate"), ("delete", f"/members/{oid}")]:
        r = getattr(client, method)(path, headers=team["admin2"]["h"])
        assert r.status_code == 409 and code(r) == "owner_protected"


def test_transfer_ownership(client, team, mails, session_factory):
    oh = team["owner"]["h"]
    url = "/organizations/current/transfer-ownership"
    r = client.post(url, json={"new_owner_user_id": team["admin2"]["user_id"], "password": "wrong-pass"}, headers=oh)
    assert r.status_code == 401 and code(r) == "invalid_password"
    for target in (team["dev"]["user_id"], team["owner"]["user_id"], "USR-NOPE"):
        r = client.post(url, json={"new_owner_user_id": target, "password": PW}, headers=oh)
        assert r.status_code == 422 and code(r) == "invalid_new_owner", target
    other = signup(client, "Other", "boss@other.example.com")
    r = client.post(url, json={"new_owner_user_id": other["user_id"], "password": PW}, headers=oh)
    assert r.status_code == 422 and code(r) == "invalid_new_owner"

    r = client.post(url, json={"new_owner_user_id": team["admin2"]["user_id"], "password": PW}, headers=oh)
    assert r.status_code == 200, r.text
    assert r.json()["owner_user_id"] == team["admin2"]["user_id"]
    assert r.json()["previous_owner_user_id"] == team["owner"]["user_id"]
    assert {(m["to"], m["is_new_owner"]) for m in mails if m["kind"] == "ownership"} == {
        ("admin2@acme.example.com", True), ("owner@acme.example.com", False)}
    assert audit(session_factory, team["id"], "organization.ownership_transferred")
    # the old owner stays an admin but lost owner rights; the new owner has them
    me = client.get(f"/members/{team['owner']['user_id']}", headers=oh).json()
    assert me["role"] == "admin" and me["is_owner"] is False
    r = client.post("/organizations/current/closure-request", json={"confirmation": "acme"}, headers=oh)
    assert code(r) == "owner_required"
    r = client.post("/organizations/current/closure-request", json={"confirmation": "acme"}, headers=team["admin2"]["h"])
    assert r.status_code == 200
    # and the former owner is no longer protected
    assert client.post(f"/members/{team['owner']['user_id']}/deactivate",
                       headers=team["admin2"]["h"]).status_code == 200


def test_platform_owner_reassignment_is_audited(client, team, mails, session_factory):
    from app.models.platform_admin import PlatformAuditLogORM
    ph = platform_headers(client)
    url = f"/platform-admin/api/companies/{team['id']}/owner"
    assert client.post(url, json={"user_id": team["admin2"]["user_id"]}, headers=ph).status_code == 422  # reason
    why = {"reason": "owner left the company for good", "evidence_ref": "SUP-77"}
    # Doc 20: refused while the current owner is an active admin (unless force + approval).
    r = client.post(url, json={"user_id": team["admin2"]["user_id"], **why}, headers=ph)
    assert r.status_code == 409 and code(r) == "owner_active"
    from app.db.models import UserORM
    db_update(session_factory, UserORM, team["owner"]["user_id"], is_active=False)
    r = client.post(url, json={"user_id": team["dev"]["user_id"], **why}, headers=ph)
    assert r.status_code == 422 and code(r) == "invalid_new_owner"
    # a company token can't use platform endpoints, a platform token can't use company ones
    assert client.post(url, json={"user_id": team["admin2"]["user_id"], **why},
                       headers=team["admin2"]["h"]).status_code == 401
    assert client.get("/members", headers=ph).status_code == 401
    r = client.post(url, json={"user_id": team["admin2"]["user_id"], **why}, headers=ph)
    assert r.status_code == 200 and r.json()["owner_user_id"] == team["admin2"]["user_id"]
    rows = db_rows(session_factory, PlatformAuditLogORM, PlatformAuditLogORM.action == "company.owner_reassigned",
                   PlatformAuditLogORM.outcome == "success")  # doc 20: refusals are audited too
    assert rows and rows[0].reason == "owner left the company for good"
    assert rows[0].before_state == {"owner_user_id": team["owner"]["user_id"]}


def test_ownerless_legacy_org_gets_no_owner_rights(client, team, session_factory):
    from app.db.models import OrganizationORM
    db_update(session_factory, OrganizationORM, team["id"], owner_user_id=None)
    r = client.patch("/settings/plan", json={"monthly_ticket_limit": 10}, headers=team["owner"]["h"])
    assert r.status_code == 403 and code(r) == "owner_required"
    r = client.post(f"/members/{team['admin2']['user_id']}/deactivate", headers=team["owner"]["h"])
    assert r.status_code == 403 and code(r) == "owner_required"


# ══════════════════════════════════════════════════════════════════════════════
# Invitation delivery
# ══════════════════════════════════════════════════════════════════════════════

def test_email_status_recorded_after_commit(client, team, outbox, monkeypatch):
    oh = team["owner"]["h"]
    inv, _ = invite(client, oh, outbox, "ok@x.example.com")
    assert inv["email_status"] == "sent" and inv["email_send_count"] == 1 and inv["email_last_sent_at"]

    monkeypatch.setattr("app.api.invitations.is_email_configured", lambda: False)
    r = client.post("/invitations", json={"email": "dev-mode@x.example.com"}, headers=oh)
    assert r.status_code == 201 and r.json()["email_status"] == "not_configured"
    assert r.json()["email_send_count"] == 0

    monkeypatch.setattr("app.api.invitations.is_email_configured", lambda: True)
    monkeypatch.setattr("app.api.invitations.send_invitation_email", lambda **kw: False)
    client.delete(f"/invitations/{inv['id']}", headers=oh)  # free a seat
    r = client.post("/invitations", json={"email": "fail@x.example.com"}, headers=oh)
    assert r.status_code == 201
    assert r.json()["email_status"] == "failed" and r.json()["email_last_error_code"] == "send_failed"


def test_sender_exception_is_not_a_500(client, team, monkeypatch):
    def boom(**kw):
        raise RuntimeError("smtp down")
    monkeypatch.setattr("app.api.invitations.send_invitation_email", boom)
    r = client.post("/invitations", json={"email": "boom@x.example.com"}, headers=team["owner"]["h"])
    assert r.status_code == 201
    assert r.json()["email_status"] == "failed" and r.json()["email_last_error_code"] == "send_exception"


def test_failed_resend_keeps_old_link_and_success_swaps(client, team, outbox, monkeypatch, no_resend_throttle):
    oh = team["owner"]["h"]
    inv, first = invite(client, oh, outbox, "keep@x.example.com")
    monkeypatch.setattr("app.api.invitations.send_invitation_email", lambda **kw: False)
    r = client.post(f"/invitations/{inv['id']}/resend", headers=oh)
    assert r.status_code == 200 and r.json()["email_status"] == "failed"
    assert client.post("/invitations/validate", json={"token": first}).json()["valid"] is True

    monkeypatch.setattr("app.api.invitations.send_invitation_email", lambda **kw: outbox.append(kw) or True)
    r = client.post(f"/invitations/{inv['id']}/resend", headers=oh)
    assert r.status_code == 200 and r.json()["email_status"] == "sent" and r.json()["email_send_count"] == 2
    second = outbox[-1]["plain_token"]
    assert client.post("/invitations/validate", json={"token": first}).json()["valid"] is False
    assert client.post("/invitations/validate", json={"token": second}).json()["valid"] is True


def test_resend_throttles(client, team, outbox, monkeypatch):
    oh = team["owner"]["h"]
    inv, _ = invite(client, oh, outbox, "spam@x.example.com")
    r = client.post(f"/invitations/{inv['id']}/resend", headers=oh)
    assert r.status_code == 429 and code(r) == "invitation_resend_too_soon"
    assert int(r.headers["Retry-After"]) >= 1
    monkeypatch.setattr("app.core.team_policy.RESEND_MIN_INTERVAL", timedelta(0))
    for _ in range(5):
        assert client.post(f"/invitations/{inv['id']}/resend", headers=oh).status_code == 200
    r = client.post(f"/invitations/{inv['id']}/resend", headers=oh)
    assert r.status_code == 429 and code(r) == "invitation_resend_limit"


def test_hourly_invitation_rate_limit(client, team, outbox, monkeypatch):
    monkeypatch.setattr("app.core.team_policy.INVITATIONS_PER_HOUR", 3)  # 2 used by the fixture
    oh = team["owner"]["h"]
    invite(client, oh, outbox, "one@x.example.com")
    r = client.post("/invitations", json={"email": "two@x.example.com"}, headers=oh)
    assert r.status_code == 429 and code(r) == "invitation_rate_limited"


def test_copy_link_fallback(client, team, outbox, session_factory):
    oh = team["owner"]["h"]
    inv, emailed = invite(client, oh, outbox, "link@x.example.com", "developer")
    assert client.post(f"/invitations/{inv['id']}/link", headers=team["dev"]["h"]).status_code == 403
    r = client.post(f"/invitations/{inv['id']}/link", headers=oh)
    assert r.status_code == 200, r.text
    url = r.json()["url"]
    token = url.split("token=", 1)[1]
    assert "/accept-invite?token=" in url and token != emailed
    assert client.post("/invitations/validate", json={"token": emailed}).json()["valid"] is False
    assert audit(session_factory, team["id"], "invitation.link_created")
    assert accept(client, token).status_code == 200


def test_admin_invitation_link_and_resend_are_owner_only(client, team, outbox, no_resend_throttle):
    inv, _ = invite(client, team["owner"]["h"], outbox, "boss2@x.example.com", "admin")
    for path in (f"/invitations/{inv['id']}/link", f"/invitations/{inv['id']}/resend"):
        r = client.post(path, headers=team["admin2"]["h"])
        assert r.status_code == 403 and code(r) == "owner_required"
    # revoking an admin invitation takes rights away: any admin may
    assert client.delete(f"/invitations/{inv['id']}", headers=team["admin2"]["h"]).status_code == 204


def test_closing_organization_accepts_no_new_members(client, team, outbox):
    oh = team["owner"]["h"]
    inv, raw = invite(client, oh, outbox, "late@x.example.com")
    assert client.post("/organizations/current/closure-request", json={"confirmation": "acme"},
                       headers=oh).status_code == 200
    for method, path, kw in [
        ("post", "/invitations", {"json": {"email": "new@x.example.com"}}),
        ("post", f"/invitations/{inv['id']}/resend", {}),
        ("post", f"/invitations/{inv['id']}/link", {}),
    ]:
        r = getattr(client, method)(path, headers=oh, **kw)
        assert r.status_code == 403 and code(r) == "organization_unavailable", path
    assert client.post("/invitations/validate", json={"token": raw}).json()["valid"] is False
    r = accept(client, raw)
    assert r.status_code == 403 and code(r) == "organization_unavailable"


def test_validate_by_post_and_deprecated_get_never_logs_token(client, team, outbox, caplog):
    _, raw = invite(client, team["owner"]["h"], outbox, "val@x.example.com")
    r = client.post("/invitations/validate", json={"token": raw})
    assert r.json()["valid"] is True and r.json()["email"] == "val@x.example.com"
    with caplog.at_level(logging.INFO):
        legacy = client.get(f"/invitations/validate/{raw}")
    assert legacy.json()["valid"] is True
    assert legacy.headers["Deprecation"] == "true" and "successor-version" in legacy.headers["Link"]
    assert raw not in caplog.text
    assert "/invitations/validate/[redacted]" in caplog.text


def test_neutral_message_for_registered_email(client, team, outbox):
    other = signup(client, "Other", "taken@other.example.com")
    r = client.post("/invitations", json={"email": "taken@other.example.com"}, headers=team["owner"]["h"])
    assert r.status_code == 409 and code(r) == "email_already_registered"
    assert detail(r)["message"] == "This person can't be invited with this email. Ask them for a different one."
    assert "registered" not in detail(r)["message"]
    assert other["organization_id"] != team["id"]


def test_invitation_audit_uses_fingerprint_not_email(client, team, outbox, session_factory, no_resend_throttle):
    oh = team["owner"]["h"]
    inv, _ = invite(client, oh, outbox, "private@x.example.com")
    client.post(f"/invitations/{inv['id']}/resend", headers=oh)
    client.post(f"/invitations/{inv['id']}/link", headers=oh)
    client.delete(f"/invitations/{inv['id']}", headers=oh)
    rows = [a for a in audit(session_factory, team["id"]) if a.resource_id == inv["id"]]
    assert {a.action for a in rows} == {"invitation.created", "invitation.resent",
                                        "invitation.link_created", "invitation.revoked"}
    for a in rows:
        assert "private@x.example.com" not in str(a.metadata_json)
        assert len(a.metadata_json["email_fingerprint"]) == 16


# ══════════════════════════════════════════════════════════════════════════════
# Revoke
# ══════════════════════════════════════════════════════════════════════════════

def test_revoke_rules(client, team, outbox, session_factory):
    from app.db.models import InvitationORM
    oh = team["owner"]["h"]
    inv, _ = invite(client, oh, outbox, "rev@x.example.com")
    assert client.delete(f"/invitations/{inv['id']}", headers=oh).status_code == 204
    row = db_rows(session_factory, InvitationORM, InvitationORM.id == inv["id"])[0]
    assert row.revoked_at is not None and row.revoked_by_user_id == team["owner"]["user_id"]
    r = client.delete(f"/invitations/{inv['id']}", headers=oh)
    assert r.status_code == 409 and code(r) == "invitation_not_pending" and detail(r)["status"] == "revoked"

    inv2, raw2 = invite(client, oh, outbox, "acc@x.example.com")
    user_id = accept(client, raw2).json()["user_id"]
    row = db_rows(session_factory, InvitationORM, InvitationORM.id == inv2["id"])[0]
    assert row.accepted_user_id == user_id
    r = client.delete(f"/invitations/{inv2['id']}", headers=oh)
    assert r.status_code == 409 and code(r) == "invitation_already_accepted"
    assert detail(r)["accepted_user_id"] == user_id

    assert code(client.delete("/invitations/INV-UNKNOWN", headers=oh)) == "invitation_not_found"
    other = signup(client, "Other", "boss@other.example.com")
    r = client.delete(f"/invitations/{inv2['id']}", headers=other["h"])
    assert r.status_code == 404 and code(r) == "invitation_not_found"


# ══════════════════════════════════════════════════════════════════════════════
# Plans, entitlements, company caps
# ══════════════════════════════════════════════════════════════════════════════

def test_single_plan_catalog(client):
    from app.services.billing_service import PLAN_LIMITS
    plans = client.get("/platform-admin/api/plans", headers=platform_headers(client)).json()
    assert [p["id"] for p in plans] == ["starter", "pro", "enterprise", "growth", "business"]
    assert {p["id"] for p in plans if p["assignable"]} == {"starter", "pro", "enterprise"}
    assert {p["id"] for p in plans if p["legacy"]} == {"growth", "business"}
    seats = {p["id"]: p["entitlements"]["max_members"] for p in plans}
    assert seats == {"starter": 5, "pro": 25, "enterprise": None, "growth": 10, "business": 50}
    # legacy numbers are the former platform catalog's
    assert PLAN_LIMITS["growth"]["monthly_ticket_limit"] == 5000 and PLAN_LIMITS["business"]["api_rate_limit"] == 500


def test_legacy_plan_keeps_its_limits(client, team, session_factory):
    from app.db.models import OrganizationORM
    db_update(session_factory, OrganizationORM, team["id"], plan="growth")
    body = client.get("/settings/plan", headers=team["owner"]["h"]).json()
    assert body["plan"] == "growth" and body["plan_assignable"] is False
    assert body["limits"]["max_members"] == 10 and body["limits"]["monthly_ticket_limit"] == 5000


def test_platform_limits_endpoint_and_seat_limit(client, team, outbox, session_factory):
    from app.models.platform_admin import PlatformAuditLogORM
    ph = platform_headers(client)
    url = f"/platform-admin/api/companies/{team['id']}/limits"
    assert client.post(url, json={"limits": {"max_members": 3}}, headers=ph).status_code == 422  # reason
    r = client.post(url, json={"limits": {"bogus": 3}, "reason": "contract change"}, headers=ph)
    assert r.status_code == 422 and code(r) == "invalid_limit"
    r = client.post(url, json={"limits": {"max_members": 0}, "reason": "contract change"}, headers=ph)
    assert r.status_code == 422 and code(r) == "invalid_limit"
    r = client.post(url, json={"limits": {"max_members": 3}, "reason": "contract change"}, headers=ph)
    assert r.status_code == 200 and r.json()["limits"]["entitlements"]["max_members"] == 3
    assert r.json()["seats"] == {"members": 3, "pending_invitations": 0, "used": 3, "limit": 3}
    assert db_rows(session_factory, PlatformAuditLogORM, PlatformAuditLogORM.action == "company.limits_changed")
    r = client.post("/invitations", json={"email": "full@x.example.com"}, headers=team["owner"]["h"])
    assert r.status_code == 409 and code(r) == "seat_limit_reached"
    assert detail(r)["limit"] == 3 and detail(r)["used"] == 3
    # null goes back to the plan default
    r = client.post(url, json={"limits": {"max_members": None}, "reason": "contract change"}, headers=ph)
    assert r.json()["limits"]["entitlements"]["max_members"] == 5


def test_company_caps_below_entitlement_only(client, team, outbox):
    oh = team["owner"]["h"]
    r = client.patch("/settings/plan", json={"max_members": 6}, headers=oh)
    assert r.status_code == 422 and code(r) == "limit_above_entitlement" and detail(r)["entitlement"] == 5
    r = client.patch("/settings/plan", json={"monthly_ticket_limit": 0}, headers=oh)
    assert r.status_code == 422 and code(r) == "invalid_limit"
    assert client.patch("/settings/plan", json={"max_members": 3}, headers=team["dev"]["h"]).status_code == 403
    r = client.patch("/settings/plan", json={"max_members": 3}, headers=oh)
    assert r.status_code == 200
    body = r.json()
    assert body["self_limits"] == {"max_members": 3} and body["limits"]["max_members"] == 3
    assert body["entitlements"]["max_members"] == 5
    r = client.post("/invitations", json={"email": "capped@x.example.com"}, headers=oh)
    assert code(r) == "seat_limit_reached"
    # null removes the cap
    assert client.patch("/settings/plan", json={"max_members": None}, headers=oh).json()["self_limits"] == {}
    assert client.post("/invitations", json={"email": "capped@x.example.com"}, headers=oh).status_code == 201


def test_effective_limit_is_used_for_enforcement(client, team):
    oh = team["owner"]["h"]
    assert client.patch("/settings/plan", json={"monthly_ticket_limit": 1}, headers=oh).status_code == 200
    assert client.post("/tickets", json={"title": "T", "message": "M"}, headers=oh).status_code == 201
    r = client.post("/tickets", json={"title": "T2", "message": "M"}, headers=oh)
    assert r.status_code == 402 and code(r) == "ticket_limit_exceeded"


def test_assign_plan_resets_overrides_and_refuses_legacy(client, team):
    ph = platform_headers(client)
    client.post(f"/platform-admin/api/companies/{team['id']}/limits",
                json={"limits": {"max_members": 3}, "reason": "temporary (doc 20)"}, headers=ph)
    r = client.post(f"/platform-admin/api/companies/{team['id']}/plan",
                    json={"plan": "pro", "reason": "upgrade signed"}, headers=ph)
    assert r.status_code == 200
    assert r.json()["limits"]["entitlements"]["max_members"] == 25
    assert r.json()["limits"]["overrides"]["max_members"] is None
    r = client.post(f"/platform-admin/api/companies/{team['id']}/plan",
                    json={"plan": "business", "reason": "upgrade signed"}, headers=ph)
    assert r.status_code == 422 and code(r) == "plan_not_assignable"
    r = client.post(f"/platform-admin/api/companies/{team['id']}/plan",
                    json={"plan": "diamond", "reason": "upgrade signed"}, headers=ph)
    assert r.status_code == 422 and code(r) == "invalid_plan"


# ══════════════════════════════════════════════════════════════════════════════
# Seats
# ══════════════════════════════════════════════════════════════════════════════

def _fill_seats(client, team, outbox):
    """3 members + 2 pending = 5/5 seats."""
    a = invite(client, team["owner"]["h"], outbox, "s1@x.example.com")
    b = invite(client, team["owner"]["h"], outbox, "s2@x.example.com")
    return a, b


def test_seats_count_members_and_pending_invitations(client, team, outbox, session_factory):
    from app.db.models import InvitationORM
    oh = team["owner"]["h"]
    (inv1, _), _ = _fill_seats(client, team, outbox)
    r = client.post("/invitations", json={"email": "s3@x.example.com"}, headers=oh)
    assert r.status_code == 409 and code(r) == "seat_limit_reached" and detail(r)["used"] == 5
    seats = client.get("/settings/plan", headers=oh).json()["seats"]
    assert seats == {"members": 3, "pending_invitations": 2, "used": 5, "limit": 5}
    # revoking frees a seat
    client.delete(f"/invitations/{inv1['id']}", headers=oh)
    assert client.post("/invitations", json={"email": "s3@x.example.com"}, headers=oh).status_code == 201
    # an expired invitation holds no seat …
    db_update(session_factory, InvitationORM, inv1["id"], status="pending",
              expires_at=now_naive() - timedelta(minutes=1))
    seats = client.get("/settings/plan", headers=oh).json()["seats"]
    assert seats["used"] == 5  # inv1 is expired: s2 + s3 pending
    # … and reissuing it (resend or link) needs one
    r = client.post(f"/invitations/{inv1['id']}/link", headers=oh)
    assert r.status_code == 409 and code(r) == "seat_limit_reached"


def test_resend_of_expired_at_full_seats(client, team, outbox, session_factory):
    from app.db.models import InvitationORM
    oh = team["owner"]["h"]
    (inv1, _), _ = _fill_seats(client, team, outbox)
    db_update(session_factory, InvitationORM, inv1["id"], expires_at=now_naive() - timedelta(minutes=1),
              email_last_sent_at=now_naive() - timedelta(hours=1))
    invite(client, oh, outbox, "s3@x.example.com")  # takes the freed seat
    r = client.post(f"/invitations/{inv1['id']}/resend", headers=oh)
    assert r.status_code == 409 and code(r) == "seat_limit_reached"


def test_accept_needs_a_member_seat(client, team, outbox):
    oh = team["owner"]["h"]
    (_, raw1), (_, raw2) = _fill_seats(client, team, outbox)
    # the owner lowers the seats below the reservations
    assert client.patch("/settings/plan", json={"max_members": 4}, headers=oh).status_code == 200
    assert accept(client, raw1).status_code == 200  # 4 members
    r = accept(client, raw2)
    assert r.status_code == 409 and code(r) == "seat_limit_reached"
    # the invitation is still pending (accept was rolled back)
    assert client.post("/invitations/validate", json={"token": raw2}).json()["valid"] is True


def test_reactivate_needs_a_seat(client, team, outbox, mails):
    oh = team["owner"]["h"]
    assert client.post(f"/members/{team['dev']['user_id']}/deactivate", headers=oh).status_code == 200
    invite(client, oh, outbox, "s1@x.example.com")
    invite(client, oh, outbox, "s2@x.example.com")
    invite(client, oh, outbox, "s3@x.example.com")  # 2 members + 3 pending = 5
    r = client.post(f"/members/{team['dev']['user_id']}/reactivate", headers=oh)
    assert r.status_code == 409 and code(r) == "seat_limit_reached"


# ══════════════════════════════════════════════════════════════════════════════
# Reactivation
# ══════════════════════════════════════════════════════════════════════════════

def test_reactivation_always_emails_and_is_audited(client, team, mails, session_factory):
    oh, dev = team["owner"]["h"], team["dev"]
    client.post(f"/members/{dev['user_id']}/deactivate", headers=oh)
    r = client.post(f"/members/{dev['user_id']}/reactivate", headers=oh)
    assert r.status_code == 200 and r.json()["notification_email_sent"] is True
    assert r.json()["require_password_reset"] is False
    assert mails[-1] == {"kind": "reactivated", "to": "dev@acme.example.com", "reset_link": None}
    rows = audit(session_factory, team["id"], "member.reactivated")
    assert rows and rows[-1].metadata_json["sign_in_reset_required"] is False
    assert login(client, "dev@acme.example.com").status_code == 200


def test_reactivation_with_password_reset(client, team, mails, session_factory):
    from app.db.models import UserORM
    oh, dev = team["owner"]["h"], team["dev"]
    client.post(f"/members/{dev['user_id']}/deactivate", headers=oh)
    r = client.post(f"/members/{dev['user_id']}/reactivate", json={"require_password_reset": True}, headers=oh)
    assert r.status_code == 200 and r.json()["require_password_reset"] is True
    link = mails[-1]["reset_link"]
    assert link and "/reset-password?token=" in link
    assert db_rows(session_factory, UserORM, UserORM.id == dev["user_id"])[0].password_hash is None
    assert login(client, "dev@acme.example.com").status_code == 401  # the old password is gone
    assert client.get("/tickets", headers=dev["h"]).status_code == 401  # old sessions revoked
    token = link.split("token=", 1)[1]
    assert client.get(f"/auth/reset-password/validate?token={token}").json()["valid"] is True


def test_reactivating_an_admin_is_owner_only(client, team, outbox, mails):
    oh = team["owner"]["h"]
    third = join(client, oh, outbox, "admin3@acme.example.com", "admin")
    client.post(f"/members/{team['admin2']['user_id']}/deactivate", headers=oh)
    r = client.post(f"/members/{team['admin2']['user_id']}/reactivate", headers=third["h"])
    assert r.status_code == 403 and code(r) == "owner_required"
    assert client.post(f"/members/{team['admin2']['user_id']}/reactivate", headers=oh).status_code == 200


# ══════════════════════════════════════════════════════════════════════════════
# One organization per user, lists
# ══════════════════════════════════════════════════════════════════════════════

def test_removed_member_can_join_another_organization(client, team, outbox):
    oh = team["owner"]["h"]
    assert client.delete(f"/members/{team['dev']['user_id']}", headers=oh).status_code == 200
    other = signup(client, "Other", "boss@other.example.com")
    _, raw = invite(client, other["h"], outbox, "dev@acme.example.com", "developer")
    r = accept(client, raw)
    assert r.status_code == 200 and r.json()["organization_id"] == other["organization_id"]


def test_member_list_envelope_filters_and_sort(client, team, outbox):
    oh = team["owner"]["h"]
    assert login(client, "dev@acme.example.com").status_code == 200
    body = client.get("/members?page_size=2", headers=oh).json()
    assert set(body) == {"items", "total", "page", "page_size", "pages"}
    assert body["total"] == 3 and body["pages"] == 2 and len(body["items"]) == 2
    assert {"is_owner", "last_login_at"} <= set(body["items"][0])
    admins = client.get("/members?role=admin", headers=oh).json()
    assert {m["email"] for m in admins["items"]} == {"owner@acme.example.com", "admin2@acme.example.com"}
    found = client.get("/members?search=DEV@ACME", headers=oh).json()["items"]
    assert [m["email"] for m in found] == ["dev@acme.example.com"]
    assert found[0]["last_login_at"] is not None
    assert client.get("/members?search=%25", headers=oh).json()["total"] == 0  # LIKE wildcards are literal
    names = [m["name"] for m in client.get("/members?sort=name_asc", headers=oh).json()["items"]]
    assert names == sorted(names, key=str.lower)
    client.post(f"/members/{team['dev']['user_id']}/deactivate", headers=oh)
    assert client.get("/members?status=deactivated", headers=oh).json()["total"] == 1
    for bad in ("page_size=0", "page_size=101", "sort=email", "role=owner", "search=" + "x" * 201):
        r = client.get(f"/members?{bad}", headers=oh)
        assert r.status_code == 422 and code(r) == "validation_error", bad


def test_invitation_list_envelope_and_legacy_member_list(client, team, outbox):
    oh = team["owner"]["h"]
    invite(client, oh, outbox, "l1@x.example.com")
    body = client.get("/invitations", headers=oh).json()
    assert set(body) == {"items", "total", "page", "page_size", "pages"} and body["page_size"] == 25
    assert body["items"][0]["email_status"] == "sent"
    legacy = client.get("/invitations/members", headers=oh)
    assert legacy.status_code == 200 and legacy.headers["Deprecation"] == "true"
    assert isinstance(legacy.json(), list)


# ══════════════════════════════════════════════════════════════════════════════
# Retention
# ══════════════════════════════════════════════════════════════════════════════

def test_old_invitations_anonymised_and_closed_orgs_purged(client, team, outbox, session_factory):
    from app.db.models import InvitationORM, OrganizationORM
    from app.services import invitation_service

    oh = team["owner"]["h"]
    old, _ = invite(client, oh, outbox, "old@x.example.com")
    client.delete(f"/invitations/{old['id']}", headers=oh)
    recent, _ = invite(client, oh, outbox, "recent@x.example.com")
    client.delete(f"/invitations/{recent['id']}", headers=oh)
    pending, _ = invite(client, oh, outbox, "pending@x.example.com")
    long_ago = now_naive() - timedelta(days=120)
    for inv_id in (old["id"], pending["id"]):
        db_update(session_factory, InvitationORM, inv_id, updated_at=long_ago)

    async def _anon():
        async with session_factory() as db:
            return await invitation_service.anonymise_old_invitations(db)
    run(_anon())
    rows = {r.id: r for r in db_rows(session_factory, InvitationORM, InvitationORM.organization_id == team["id"])}
    assert rows[old["id"]].email.endswith("@anonymised.invalid")
    assert rows[recent["id"]].email == "recent@x.example.com"
    assert rows[pending["id"]].email == "pending@x.example.com"

    db_update(session_factory, OrganizationORM, team["id"], status="closed",  # doc 20: finalized closure
              closure_requested_at=now_naive() - timedelta(days=40), suspended_at=now_naive() - timedelta(days=40),
              closed_at=now_naive() - timedelta(days=10))

    async def _purge():
        async with session_factory() as db:
            return await invitation_service.purge_closed_organizations(db)
    assert run(_purge()) == len(rows)
    assert db_rows(session_factory, InvitationORM, InvitationORM.organization_id == team["id"]) == []
