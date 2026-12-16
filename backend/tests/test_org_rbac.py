"""Organizations, memberships & RBAC (doc 11).

End-to-end through the HTTP API wherever possible: real signup, real login,
real invitation tokens (captured from the mail sender), so the tests exercise
the same code paths as production. Covers:

* organization naming / slugs / closure requests
* the admin / developer / viewer permission matrix, 401 vs 403
* invitations: hashing, expiry, reissue, resend, revoke, acceptance rules
* membership lifecycle: role change, last-admin protection, deactivate,
  reactivate, soft removal, API keys created by the member
* suspension: login, tokens, widget, API keys, sockets, acceptance
* tenant isolation across two organizations, including tool-call IDOR
* audit rows for every administrative event, without secrets
"""
from __future__ import annotations

import asyncio
import hashlib
import json
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from starlette.websockets import WebSocketDisconnect
from platform_support import platform_headers, platform_token  # noqa: E402  (doc 20)

PW = "Password123!"


# ── helpers ──────────────────────────────────────────────────────────────────

def H(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def code(resp) -> str | None:
    body = resp.json()
    detail = body.get("detail", body.get("error"))
    return detail.get("code") if isinstance(detail, dict) else None


def signup(client, org_name: str, email: str, name: str = "Owner") -> dict:
    r = client.post("/organizations", json={
        "org_name": org_name, "admin_email": email, "admin_name": name, "password": PW,
    })
    assert r.status_code == 201, r.text
    return r.json()


def login(client, email: str, password: str = PW):
    return client.post("/auth/login", json={"email": email, "password": password})


@pytest.fixture()
def outbox(monkeypatch):
    """Capture invitation mails (the only place a raw token ever goes)."""
    sent: list[dict] = []
    monkeypatch.setattr("app.api.invitations.send_invitation_email", lambda **kw: sent.append(kw) or True)
    return sent


def invite(client, admin_token: str, outbox: list, email: str, role: str = "viewer") -> tuple[dict, str]:
    r = client.post("/invitations", json={"email": email, "role": role}, headers=H(admin_token))
    assert r.status_code == 201, r.text
    return r.json(), outbox[-1]["plain_token"]


def accept(client, token: str, name: str = "Member", **extra):
    return client.post("/invitations/accept", json={"token": token, "name": name, "password": PW, **extra})


def join(client, admin_token, outbox, email, role) -> dict:
    """Invite + accept; returns the acceptance body (user_id, access_token…)."""
    _, raw = invite(client, admin_token, outbox, email, role)
    r = accept(client, raw)
    assert r.status_code == 200, r.text
    return r.json()


def run(coro):
    return asyncio.run(coro)


def db_rows(session_factory, model, *where):
    async def _q():
        async with session_factory() as db:
            return (await db.execute(select(model).where(*where))).scalars().all()
    return run(_q())


def db_update(session_factory, model, row_id, **values):
    async def _u():
        async with session_factory() as db:
            row = await db.get(model, row_id)
            for k, v in values.items():
                setattr(row, k, v)
            await db.commit()
    run(_u())


@pytest.fixture()
def org(client, outbox):
    """One organization with an admin, a developer and a viewer."""
    owner = signup(client, "Acme", "owner@acme.example.com")
    dev = join(client, owner["access_token"], outbox, "dev@acme.example.com", "developer")
    viewer = join(client, owner["access_token"], outbox, "viewer@acme.example.com", "viewer")
    return {
        "id": owner["organization_id"],
        "admin": owner, "developer": dev, "viewer": viewer,
    }




def _audit_actions(session_factory, org_id: str) -> list:
    from app.db.models import AuditLogORM
    return db_rows(session_factory, AuditLogORM, AuditLogORM.organization_id == org_id)


# ══════════════════════════════════════════════════════════════════════════════
# Organizations
# ══════════════════════════════════════════════════════════════════════════════

def test_signup_normalizes_name_and_derives_slug(client):
    body = signup(client, "  Acme    Rockets  ", "a@rockets.example.com")
    r = client.get("/organizations/current", headers=H(body["access_token"]))
    assert r.status_code == 200
    assert r.json()["name"] == "Acme Rockets"
    assert r.json()["slug"] == "acme-rockets"
    assert r.json()["status"] == "active"


def test_signup_rejects_blank_org_name(client):
    r = client.post("/organizations", json={
        "org_name": "   ", "admin_email": "x@blank.example.com", "admin_name": "X", "password": PW,
    })
    assert r.status_code == 422


def test_slug_collisions_get_sequential_suffixes(client):
    slugs = []
    for i in range(3):
        body = signup(client, "Globex", f"o{i}@globex.example.com")
        slugs.append(client.get("/organizations/current", headers=H(body["access_token"])).json()["slug"])
    assert slugs == ["globex", "globex-2", "globex-3"]


def test_rename_normalizes_and_keeps_slug(client, org):
    t = org["admin"]["access_token"]
    r = client.patch("/settings/workspace", json={"name": "  Acme   Holdings "}, headers=H(t))
    assert r.status_code == 200, r.text
    cur = client.get("/organizations/current", headers=H(t)).json()
    assert cur["name"] == "Acme Holdings"
    assert cur["slug"] == "acme"
    assert client.patch("/settings/workspace", json={"name": "   "}, headers=H(t)).status_code == 422


def test_current_org_visible_to_every_role(client, org):
    for role in ("admin", "developer", "viewer"):
        r = client.get("/organizations/current", headers=H(org[role]["access_token"]))
        assert r.status_code == 200
        assert r.json()["id"] == org["id"]


def test_closure_request_flow(client, org, session_factory):
    admin = H(org["admin"]["access_token"])
    for role in ("developer", "viewer"):
        r = client.post("/organizations/current/closure-request", json={"confirmation": "acme"},
                        headers=H(org[role]["access_token"]))
        assert r.status_code == 403

    r = client.post("/organizations/current/closure-request", json={"confirmation": "wrong"}, headers=admin)
    assert r.status_code == 422 and code(r) == "confirmation_mismatch"

    r = client.post("/organizations/current/closure-request",
                    json={"confirmation": "acme", "reason": "moving on (doc 20)"}, headers=admin)
    assert r.status_code == 200, r.text
    cur = client.get("/organizations/current", headers=admin).json()
    assert cur["closure_requested_at"] is not None
    assert cur["status"] == "active"  # a request only: final closure is a platform decision

    r = client.post("/organizations/current/closure-request", json={"confirmation": "acme"}, headers=admin)
    assert r.status_code == 409

    assert client.delete("/organizations/current/closure-request", headers=admin).status_code == 200
    assert client.get("/organizations/current", headers=admin).json()["closure_requested_at"] is None
    assert client.delete("/organizations/current/closure-request", headers=admin).status_code == 404

    actions = {a.action for a in _audit_actions(session_factory, org["id"])}
    assert {"organization.closure_requested", "organization.closure_cancelled"} <= actions


# ══════════════════════════════════════════════════════════════════════════════
# RBAC matrix
# ══════════════════════════════════════════════════════════════════════════════

def test_unauthenticated_requests_get_401(client):
    for method, path in [
        ("get", "/members"), ("get", "/invitations"), ("post", "/invitations"),
        ("get", "/organizations/current"), ("get", "/tickets"), ("post", "/api-keys"),
    ]:
        r = getattr(client, method)(path, **({"json": {}} if method == "post" else {}))
        assert r.status_code == 401, (method, path, r.status_code)


def test_garbage_token_gets_401(client):
    assert client.get("/members", headers=H("not-a-jwt")).status_code == 401


@pytest.mark.parametrize("role,expected", [
    ("admin", {"invite": 201, "members": 200, "settings": 200, "plan_ok": True, "api_key": 201,
               "ticket_write": 201, "ticket_read": 200,
               "customer_read": 200, "customer_write": 201, "customer_admin": 204,
               "usage_counts": 200, "usage_costs": 200, "costs_visible": True}),
    ("developer", {"invite": 403, "members": 403, "settings": 403, "plan_ok": False, "api_key": 201,
                   "ticket_write": 201, "ticket_read": 200,
                   "customer_read": 200, "customer_write": 201, "customer_admin": 403,
                   "usage_counts": 200, "usage_costs": 403, "costs_visible": False}),
    ("viewer", {"invite": 403, "members": 403, "settings": 403, "plan_ok": False, "api_key": 403,
                "ticket_write": 403, "ticket_read": 200,
                "customer_read": 200, "customer_write": 403, "customer_admin": 403,
                "usage_counts": 200, "usage_costs": 403, "costs_visible": False}),
])
def test_permission_matrix(client, org, outbox, role, expected):
    h = H(org[role]["access_token"])
    assert client.post("/invitations", json={"email": f"n-{role}@acme.example.com"}, headers=h).status_code == expected["invite"]
    assert client.get("/members", headers=h).status_code == expected["members"]
    assert client.patch("/settings/workspace", json={"name": "Acme"}, headers=h).status_code == expected["settings"]
    plan = client.patch("/settings/plan", json={"plan": "starter"}, headers=h)
    assert (plan.status_code != 403) is expected["plan_ok"]
    assert client.post("/api-keys", json={"name": f"k-{role}", "scopes": ["tickets:read", "tickets:write"]}, headers=h).status_code == expected["api_key"]
    assert client.post("/tickets", json={"title": "T", "message": "M"}, headers=h).status_code == expected["ticket_write"]
    assert client.get("/tickets", headers=h).status_code == expected["ticket_read"]
    # Customers (doc 15): read = everyone, write = admin + developer, merge/erase = admin.
    cust = client.post("/customers", json={"email": f"m-{role}@cust.example.com"},
                       headers=H(org["admin"]["access_token"])).json()
    assert client.get("/customers", headers=h).status_code == expected["customer_read"]
    assert client.post("/customers", json={"email": f"w-{role}@cust.example.com"}, headers=h).status_code == expected["customer_write"]
    assert client.delete(f"/customers/{cust['id']}", headers=h).status_code == expected["customer_admin"]
    # Usage (doc 16): counts = everyone; costs, AI cost breakdown and request logs = admin.
    summary = client.get("/usage/summary", headers=h)
    assert summary.status_code == expected["usage_counts"]
    assert summary.json()["costs_visible"] is expected["costs_visible"]
    for path in ("/usage/ai-costs", "/usage/requests", "/usage/requests/summary"):
        assert client.get(path, headers=h).status_code == expected["usage_costs"], path


def test_forbidden_uses_error_envelope(client, org):
    r = client.get("/members", headers=H(org["viewer"]["access_token"]))
    assert r.status_code == 403
    assert code(r) == "forbidden"


def test_role_is_read_from_database_not_token(client, org):
    """Demoting a developer takes effect on their existing access token."""
    dev = org["developer"]
    h = H(dev["access_token"])
    assert client.post("/api-keys", json={"name": "before", "scopes": ["tickets:read", "tickets:write"]}, headers=h).status_code == 201
    r = client.patch(f"/members/{dev['user_id']}/role", json={"role": "viewer"},
                     headers=H(org["admin"]["access_token"]))
    assert r.status_code == 200
    assert client.post("/api-keys", json={"name": "after", "scopes": ["tickets:read", "tickets:write"]}, headers=h).status_code == 403


def test_platform_admin_and_company_tokens_are_separate(client, org):
    platform = platform_token(client)
    # company admin JWT cannot reach platform routes
    assert client.get("/platform-admin/api/users", headers=H(org["admin"]["access_token"])).status_code == 401
    # platform token is not a company identity
    assert client.get("/members", headers=H(platform)).status_code == 401
    # there is no company role that maps to platform admin
    r = client.patch(f"/members/{org['viewer']['user_id']}/role", json={"role": "platform_admin"},
                     headers=H(org["admin"]["access_token"]))
    assert r.status_code == 422


def test_platform_users_listing_and_admin_recovery(client, org, session_factory):
    platform = platform_headers(client)
    r = client.get(f"/platform-admin/api/users?company_id={org['id']}", headers=platform)
    assert r.status_code == 200
    body = r.json()
    assert len(body["items"]) == 3
    assert "password_hash" not in json.dumps(body)

    viewer_id = org["viewer"]["user_id"]
    why = {"reason": "owner left the company and no admin remains", "evidence_ref": "SUP-1234"}
    url = f"/platform-admin/api/companies/{org['id']}/users/{viewer_id}/recover-admin"
    # Doc 20: only when the company has no active admin.
    r = client.post(url, json=why, headers=platform)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "active_admin_exists"
    from app.db.models import UserORM as _U
    exec_sql = __import__("asyncio").run

    async def _deactivate_admins():
        from sqlalchemy import update as _upd
        async with session_factory() as db:
            await db.execute(_upd(_U).where(_U.organization_id == org["id"], _U.role == "admin").values(is_active=False))
            await db.commit()
    exec_sql(_deactivate_admins())
    r = client.post(url, json=why, headers=platform)
    assert r.status_code == 200, r.text
    from app.db.models import UserORM
    assert db_rows(session_factory, UserORM, UserORM.id == viewer_id)[0].role == "admin"

    # a user id from another company cannot be recovered under this company
    other = signup(client, "Other", "o@other.example.com")
    r = client.post(f"/platform-admin/api/companies/{org['id']}/users/{other['user_id']}/recover-admin",
                    json={"reason": "wrong company id used for recovery", "evidence_ref": "SUP-1"}, headers=platform)
    assert r.status_code == 404


# ══════════════════════════════════════════════════════════════════════════════
# Invitations
# ══════════════════════════════════════════════════════════════════════════════

def test_invitation_token_is_hashed_and_expires_in_7_days(client, org, outbox, session_factory):
    inv, raw = invite(client, org["admin"]["access_token"], outbox, "Hash@Acme.example.com", "developer")
    from app.db.models import InvitationORM
    row = db_rows(session_factory, InvitationORM, InvitationORM.id == inv["id"])[0]
    assert row.email == "hash@acme.example.com"
    assert row.token_hash == hashlib.sha256(raw.encode()).hexdigest()
    assert raw not in json.dumps(inv)
    delta = row.expires_at - row.created_at
    assert timedelta(days=6, hours=23) < delta <= timedelta(days=7, minutes=1)


def test_accept_takes_org_and_role_only_from_invitation(client, org, outbox):
    other = signup(client, "Evil", "evil@evil.example.com")
    _, raw = invite(client, org["admin"]["access_token"], outbox, "joiner@acme.example.com", "viewer")
    r = accept(client, raw, role="admin", organization_id=other["organization_id"])
    assert r.status_code == 200
    assert r.json()["role"] == "viewer"
    assert r.json()["organization_id"] == org["id"]
    # accepted token is single-use
    assert accept(client, raw).status_code == 400


def test_invitation_create_ignores_client_supplied_org(client, org, outbox, session_factory):
    other = signup(client, "Elsewhere", "e@else.example.com")
    r = client.post("/invitations", json={"email": "z@acme.example.com", "role": "viewer",
                                          "organization_id": other["organization_id"]},
                    headers=H(org["admin"]["access_token"]))
    assert r.status_code == 201
    from app.db.models import InvitationORM
    assert db_rows(session_factory, InvitationORM, InvitationORM.id == r.json()["id"])[0].organization_id == org["id"]


def test_invitation_validation_rules(client, org, outbox):
    h = H(org["admin"]["access_token"])
    assert client.post("/invitations", json={"email": "bad", "role": "viewer"}, headers=h).status_code == 422
    r = client.post("/invitations", json={"email": "x@acme.example.com", "role": "manager"}, headers=h)
    assert r.status_code == 422 and code(r) == "invalid_role"
    invite(client, org["admin"]["access_token"], outbox, "dup@acme.example.com")
    r = client.post("/invitations", json={"email": "DUP@acme.example.com", "role": "developer"}, headers=h)
    assert r.status_code == 409 and code(r) == "invitation_pending"
    r = client.post("/invitations", json={"email": "dev@acme.example.com", "role": "viewer"}, headers=h)
    assert r.status_code == 409 and code(r) == "member_exists"
    signup(client, "Taken", "taken@else.example.com")
    r = client.post("/invitations", json={"email": "taken@else.example.com", "role": "viewer"}, headers=h)
    assert r.status_code == 409 and code(r) == "email_already_registered"


def test_expired_invitation_rejected_then_reissued(client, org, outbox, session_factory):
    from app.db.models import InvitationORM
    inv, old = invite(client, org["admin"]["access_token"], outbox, "late@acme.example.com")
    db_update(session_factory, InvitationORM, inv["id"],
              expires_at=datetime.now(UTC).replace(tzinfo=None) - timedelta(minutes=1))
    assert client.get(f"/invitations/validate/{old}").json()["valid"] is False
    assert accept(client, old).status_code == 400

    # a new invitation for the same email is allowed once the old one expired
    _, new = invite(client, org["admin"]["access_token"], outbox, "late@acme.example.com")
    assert accept(client, new).status_code == 200


def test_resend_rotates_token_and_reissues_expired(client, org, outbox, session_factory, monkeypatch):
    from app.db.models import InvitationORM
    # Doc 18: the new link replaces the old one only when the email was really sent, and
    # resends are throttled; this test is about rotation, so mail "works" and no throttle.
    monkeypatch.setattr("app.api.invitations.is_email_configured", lambda: True)
    monkeypatch.setattr("app.core.team_policy.RESEND_MIN_INTERVAL", timedelta(0))
    h = H(org["admin"]["access_token"])
    inv, first = invite(client, org["admin"]["access_token"], outbox, "again@acme.example.com")
    r = client.post(f"/invitations/{inv['id']}/resend", headers=h)
    assert r.status_code == 200, r.text
    second = outbox[-1]["plain_token"]
    assert second != first
    assert client.get(f"/invitations/validate/{first}").json()["valid"] is False

    db_update(session_factory, InvitationORM, inv["id"],
              expires_at=datetime.now(UTC).replace(tzinfo=None) - timedelta(minutes=1))
    r = client.post(f"/invitations/{inv['id']}/resend", headers=h)
    assert r.status_code == 200
    assert r.json()["status"] == "pending"
    assert accept(client, outbox[-1]["plain_token"]).status_code == 200
    # accepted invitations cannot be resent
    r = client.post(f"/invitations/{inv['id']}/resend", headers=h)
    assert r.status_code == 409 and code(r) == "invitation_not_resendable"


def test_revoked_invitation_rejected_and_new_one_allowed(client, org, outbox):
    h = H(org["admin"]["access_token"])
    inv, raw = invite(client, org["admin"]["access_token"], outbox, "gone@acme.example.com")
    assert client.delete(f"/invitations/{inv['id']}", headers=h).status_code == 204
    assert accept(client, raw).status_code == 400
    assert client.post(f"/invitations/{inv['id']}/resend", headers=h).status_code == 409
    _, raw2 = invite(client, org["admin"]["access_token"], outbox, "gone@acme.example.com", "developer")
    r = accept(client, raw2)
    assert r.status_code == 200 and r.json()["role"] == "developer"


def test_invitation_list_pagination_and_status_filter(client, org, outbox):
    h = H(org["admin"]["access_token"])
    # Starter has 5 seats (doc 18): 3 members + 2 pending; revoking frees the seat for p2.
    ids = [invite(client, org["admin"]["access_token"], outbox, f"p{i}@acme.example.com")[0]["id"] for i in range(2)]
    client.delete(f"/invitations/{ids[0]}", headers=h)
    invite(client, org["admin"]["access_token"], outbox, "p2@acme.example.com")
    r = client.get("/invitations?page_size=2&page=1", headers=h)
    assert r.status_code == 200
    body = r.json()  # doc 18: {items, total, page, page_size, pages}
    assert len(body["items"]) == 2 and body["total"] == 3 and body["pages"] == 2
    assert r.headers["X-Total-Count"] == "3"
    pending = client.get("/invitations?status=pending", headers=h)
    assert pending.json()["total"] == 2
    assert {i["status"] for i in pending.json()["items"]} == {"pending"}


def test_invitations_are_tenant_isolated(client, org, outbox):
    inv, _ = invite(client, org["admin"]["access_token"], outbox, "iso@acme.example.com")
    other = H(signup(client, "Initech", "boss@initech.example.com")["access_token"])
    assert all(i["id"] != inv["id"] for i in client.get("/invitations", headers=other).json()["items"])
    assert client.delete(f"/invitations/{inv['id']}", headers=other).status_code == 404
    assert client.post(f"/invitations/{inv['id']}/resend", headers=other).status_code == 404


def test_accept_requires_name(client, org, outbox):
    _, raw = invite(client, org["admin"]["access_token"], outbox, "noname@acme.example.com")
    r = accept(client, raw, name="   ")
    assert r.status_code == 422


def test_invitation_audit_rows_contain_no_secrets(client, org, outbox, session_factory):
    h = H(org["admin"]["access_token"])
    inv, raw = invite(client, org["admin"]["access_token"], outbox, "aud@acme.example.com")
    client.post(f"/invitations/{inv['id']}/resend", headers=h)
    raw2 = outbox[-1]["plain_token"]
    accept(client, raw2)
    inv2, raw3 = invite(client, org["admin"]["access_token"], outbox, "aud2@acme.example.com")
    client.delete(f"/invitations/{inv2['id']}", headers=h)

    rows = _audit_actions(session_factory, org["id"])
    actions = [r.action for r in rows]
    for a in ("invitation.created", "invitation.resent", "invitation.accepted", "invitation.revoked"):
        assert a in actions
    dump = json.dumps([getattr(r, "metadata_", None) or getattr(r, "details", None) for r in rows], default=str)
    for secret in (raw, raw2, raw3, PW):
        assert secret not in dump


# ══════════════════════════════════════════════════════════════════════════════
# Membership lifecycle
# ══════════════════════════════════════════════════════════════════════════════

def test_member_list_and_get(client, org):
    h = H(org["admin"]["access_token"])
    r = client.get("/members?page_size=2", headers=h)
    assert r.status_code == 200
    assert r.headers["X-Total-Count"] == "3"
    assert r.json()["total"] == 3 and len(r.json()["items"]) == 2
    one = client.get(f"/members/{org['developer']['user_id']}", headers=h).json()
    assert one["role"] == "developer" and one["status"] == "active"
    assert "password_hash" not in one


def test_role_change_and_audit(client, org, session_factory):
    h = H(org["admin"]["access_token"])
    uid = org["viewer"]["user_id"]
    r = client.patch(f"/members/{uid}/role", json={"role": "developer"}, headers=h)
    assert r.status_code == 200 and r.json()["role"] == "developer"
    r = client.patch(f"/members/{uid}/role", json={"role": "owner"}, headers=h)
    assert r.status_code == 422 and code(r) == "invalid_role"
    assert "member.role_changed" in {a.action for a in _audit_actions(session_factory, org["id"])}


def test_last_admin_is_protected(client, org):
    admin = org["admin"]
    h = H(admin["access_token"])
    # Doc 18: the signing-up admin is the owner, which can't step down (transfer first).
    r = client.patch(f"/members/{admin['user_id']}/role", json={"role": "developer"}, headers=h)
    assert r.status_code == 409 and code(r) == "owner_protected"
    r = client.delete(f"/members/{admin['user_id']}", headers=h)
    assert r.status_code == 409
    r = client.post(f"/members/{admin['user_id']}/deactivate", headers=h)
    assert r.status_code == 409


def test_second_admin_can_demote_first_but_one_admin_remains(client, org):
    # Doc 18: only the owner promotes; the owner can't be demoted by anyone; a non-owner
    # admin can't demote the owner but may step down themselves.
    h = H(org["admin"]["access_token"])
    dev = org["developer"]
    assert client.patch(f"/members/{dev['user_id']}/role", json={"role": "admin"}, headers=h).status_code == 200
    r = client.patch(f"/members/{org['admin']['user_id']}/role", json={"role": "viewer"},
                     headers=H(dev["access_token"]))
    assert r.status_code == 409 and code(r) == "owner_protected"
    r = client.patch(f"/members/{dev['user_id']}/role", json={"role": "viewer"}, headers=H(dev["access_token"]))
    assert r.status_code == 200
    # the owner remains the one active admin and still can't step down
    r = client.patch(f"/members/{org['admin']['user_id']}/role", json={"role": "viewer"}, headers=h)
    assert r.status_code == 409


def test_deactivate_revokes_access_and_reactivate_restores(client, org, session_factory):
    h = H(org["admin"]["access_token"])
    dev = org["developer"]
    assert client.get("/tickets", headers=H(dev["access_token"])).status_code == 200

    r = client.post(f"/members/{dev['user_id']}/deactivate", headers=h)
    assert r.status_code == 200 and r.json()["status"] == "deactivated"
    assert client.get("/tickets", headers=H(dev["access_token"])).status_code == 401
    assert client.post("/auth/refresh", json={"refresh_token": dev["refresh_token"]}).status_code == 401
    assert login(client, "dev@acme.example.com").status_code in (401, 403)
    assert client.post(f"/members/{dev['user_id']}/deactivate", headers=h).status_code == 409
    assert client.get("/members?status=deactivated", headers=h).headers["X-Total-Count"] == "1"

    r = client.post(f"/members/{dev['user_id']}/reactivate", headers=h)
    assert r.status_code == 200 and r.json()["status"] == "active"
    assert login(client, "dev@acme.example.com").status_code == 200

    actions = {a.action for a in _audit_actions(session_factory, org["id"])}
    assert {"member.deactivated", "member.reactivated"} <= actions


def test_admin_cannot_deactivate_or_remove_self(client, org):
    h = H(org["admin"]["access_token"])
    dev = org["developer"]
    client.patch(f"/members/{dev['user_id']}/role", json={"role": "admin"}, headers=h)
    r = client.post(f"/members/{org['admin']['user_id']}/deactivate", headers=h)
    assert r.status_code == 409 and code(r) == "cannot_deactivate_self"
    assert client.delete(f"/members/{org['admin']['user_id']}", headers=h).status_code == 409


def test_remove_member_soft_deletes_releases_email_and_keeps_api_keys(client, org, outbox, session_factory):
    h = H(org["admin"]["access_token"])
    dev = org["developer"]
    key = client.post("/api-keys", json={"name": "dev-key", "scopes": ["tickets:read", "tickets:write"]}, headers=H(dev["access_token"])).json()
    ticket = client.post("/tickets", json={"title": "by dev", "message": "m"}, headers=H(dev["access_token"])).json()

    r = client.delete(f"/members/{dev['user_id']}", headers=h)
    assert r.status_code == 200, r.text
    assert key["id"] in json.dumps(r.json()["api_keys_created_by_member"])

    # access is gone, the member is no longer listed or addressable
    assert client.get("/tickets", headers=H(dev["access_token"])).status_code == 401
    assert login(client, "dev@acme.example.com").status_code == 401
    assert client.get(f"/members/{dev['user_id']}", headers=h).status_code == 404
    assert client.post(f"/members/{dev['user_id']}/reactivate", headers=h).status_code == 404
    assert client.get("/members", headers=h).headers["X-Total-Count"] == "2"

    # history kept: the user row and their ticket still exist
    from app.db.models import TicketORM, UserORM
    row = db_rows(session_factory, UserORM, UserORM.id == dev["user_id"])[0]
    assert row.removed_at is not None and row.password_hash is None
    assert row.email != "dev@acme.example.com"
    assert db_rows(session_factory, TicketORM, TicketORM.id == ticket["id"])

    # org-owned API key keeps working
    assert client.get(f"/v1/tickets/{ticket['id']}", headers={"X-API-Key": key["key"]}).status_code == 200

    # email released: the same address can be invited again
    rejoined = join(client, org["admin"]["access_token"], outbox, "dev@acme.example.com", "viewer")
    assert rejoined["user_id"] != dev["user_id"]
    assert "member.removed" in {a.action for a in _audit_actions(session_factory, org["id"])}


def test_members_of_other_org_are_not_addressable(client, org):
    other = H(signup(client, "Hooli", "gavin@hooli.example.com")["access_token"])
    target = org["developer"]["user_id"]
    assert client.get(f"/members/{target}", headers=other).status_code == 404
    assert client.patch(f"/members/{target}/role", json={"role": "viewer"}, headers=other).status_code == 404
    assert client.post(f"/members/{target}/deactivate", headers=other).status_code == 404
    assert client.delete(f"/members/{target}", headers=other).status_code == 404
    listed = {m["id"] for m in client.get("/members", headers=other).json()["items"]}
    assert target not in listed and len(listed) == 1


# ══════════════════════════════════════════════════════════════════════════════
# Suspension
# ══════════════════════════════════════════════════════════════════════════════

def test_suspension_blocks_every_entry_point(client, org, outbox):
    admin = org["admin"]
    h = H(admin["access_token"])
    api_key = client.post("/api-keys", json={"name": "k", "scopes": ["tickets:read", "tickets:write"]}, headers=h).json()["key"]
    widget_key = client.post("/settings/widget", json={"name": "Site"}, headers=h).json()["key"]
    _, pending_token = invite(client, admin["access_token"], outbox, "pending@acme.example.com")
    client.post(f"/members/{org['developer']['user_id']}/deactivate", headers=h)

    platform = platform_headers(client)
    r = client.post(f"/platform-admin/api/companies/{org['id']}/suspend",
                    json={"reason": "billing dispute"}, headers=platform)
    assert r.status_code == 200, r.text

    # Doc 20: the owner keeps a restricted session (status + export); nothing else works.
    owner_login = login(client, "owner@acme.example.com")
    assert owner_login.status_code == 200
    restricted = H(owner_login.json()["access_token"])
    assert client.get("/organizations/current", headers=restricted).json()["restricted"] is True
    assert client.get("/tickets", headers=restricted).status_code == 403
    assert client.get("/tickets", headers=h).status_code == 403
    assert client.post("/tickets", json={"title": "t", "message": "m"}, headers=h).status_code == 403
    assert client.get("/v1/tickets/TKT-ANY", headers={"X-API-Key": api_key}).status_code == 403
    assert client.post("/widget/tickets", json={"name": "N", "email": "n@x.example.com", "message": "hi"},
                       headers={"X-Widget-Key": widget_key}).status_code == 503  # doc 20: support_unavailable
    r = accept(client, pending_token)
    assert r.status_code == 403 and code(r) == "organization_unavailable"
    assert client.get(f"/invitations/validate/{pending_token}").json()["valid"] is False
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(f"/ws/tickets?token={admin['access_token']}") as ws:
            ws.receive_text()

    r = client.post(f"/platform-admin/api/companies/{org['id']}/restore",
                    json={"reason": "dispute settled"}, headers=platform)
    assert r.status_code == 200
    assert client.get("/tickets", headers=h).status_code == 200
    assert accept(client, pending_token).status_code == 200


# ══════════════════════════════════════════════════════════════════════════════
# WebSockets
# ══════════════════════════════════════════════════════════════════════════════

def test_websocket_accepts_active_member(client, org):
    with client.websocket_connect(f"/ws/tickets?token={org['viewer']['access_token']}") as ws:
        ws.close()


def test_websocket_rejects_refresh_token_and_deactivated_member(client, org):
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(f"/ws/tickets?token={org['viewer']['refresh_token']}") as ws:
            ws.receive_text()
    client.post(f"/members/{org['viewer']['user_id']}/deactivate", headers=H(org["admin"]["access_token"]))
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(f"/ws/notifications?token={org['viewer']['access_token']}") as ws:
            ws.receive_text()


# ══════════════════════════════════════════════════════════════════════════════
# Tenant isolation across two organizations
# ══════════════════════════════════════════════════════════════════════════════

def test_two_orgs_cannot_see_each_others_data(client, org):
    a = H(org["admin"]["access_token"])
    b_body = signup(client, "Umbrella", "ceo@umbrella.example.com")
    b = H(b_body["access_token"])

    ticket = client.post("/tickets", json={"title": "secret A", "message": "m"}, headers=a).json()
    key_a = client.post("/api-keys", json={"name": "A key", "scopes": ["tickets:read", "tickets:write"]}, headers=a).json()
    src = client.post("/knowledge/sources", json={"name": "A docs"}, headers=a)

    assert client.get(f"/tickets/{ticket['id']}", headers=b).status_code == 404
    assert ticket["id"] not in json.dumps(client.get("/tickets", headers=b).json())
    assert all(k["id"] != key_a["id"] for k in client.get("/api-keys", headers=b).json())
    assert client.delete(f"/api-keys/{key_a['id']}", headers=b).status_code == 404
    if src.status_code in (200, 201):
        assert "A docs" not in json.dumps(client.get("/knowledge/sources", headers=b).json())
    assert client.get("/organizations/current", headers=b).json()["id"] == b_body["organization_id"]
    # B's API key cannot read A's ticket through /v1
    key_b = client.post("/api-keys", json={"name": "B key", "scopes": ["tickets:read", "tickets:write"]}, headers=b).json()["key"]
    r = client.get(f"/v1/tickets/{ticket['id']}", headers={"X-API-Key": key_b})
    assert r.status_code == 404 and "secret A" not in r.text


def test_tool_invocation_cannot_target_other_org_records(client, org):
    a = H(org["admin"]["access_token"])
    b = H(signup(client, "Cyberdyne", "miles@cyberdyne.example.com")["access_token"])
    ticket_a = client.post("/tickets", json={"title": "A only", "message": "m"}, headers=a).json()["id"]
    ticket_b = client.post("/tickets", json={"title": "B own", "message": "m"}, headers=b).json()["id"]

    # direct foreign ticket id
    r = client.post("/ai/tools/get_ticket/invoke", json={"ticket_id": ticket_a}, headers=b)
    assert r.status_code == 404
    # own ticket at top level, foreign id smuggled in the arguments
    r = client.post("/ai/tools/get_ticket/invoke",
                    json={"ticket_id": ticket_b, "arguments": {"ticket_id": ticket_a}}, headers=b)
    assert r.status_code == 404
    assert "A only" not in r.text
    # client-supplied organization_id in the arguments is overridden
    r = client.post("/ai/tools/get_ticket/invoke",
                    json={"arguments": {"ticket_id": ticket_a, "organization_id": org["id"]}}, headers=b)
    assert r.status_code == 404
    # sanity: own ticket works
    assert client.post("/ai/tools/get_ticket/invoke", json={"ticket_id": ticket_b}, headers=b).status_code == 200
