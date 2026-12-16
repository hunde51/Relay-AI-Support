"""Customer business rules (doc 15).

Identity (normalised email, external_id, environments), safe creation from the
portal, /v1, widget and email, ticket links, lifecycle (update, merge, archive,
erase, closure purge), lists, permissions, the /v1 customer API and tenant
isolation.
"""
from __future__ import annotations

import asyncio
from datetime import timedelta

import pytest
from sqlalchemy import select

from app.core import customer_policy as cp
from app.models.base import utc_now

PW = "Password123!"


# ── helpers ──────────────────────────────────────────────────────────────────

def H(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def K(key: str) -> dict:
    return {"X-API-Key": key}


def code(resp) -> str | None:
    d = resp.json().get("detail")
    return d.get("code") if isinstance(d, dict) else None


def run(coro):
    return asyncio.run(coro)


def signup(client, org_name: str, email: str) -> dict:
    r = client.post("/organizations", json={
        "org_name": org_name, "admin_email": email, "admin_name": "Owner", "password": PW,
    })
    assert r.status_code == 201, r.text
    return r.json()


@pytest.fixture()
def outbox(monkeypatch):
    sent: list[dict] = []
    monkeypatch.setattr("app.api.invitations.send_invitation_email", lambda **kw: sent.append(kw) or True)
    return sent


def join(client, admin_token, outbox, email, role) -> dict:
    r = client.post("/invitations", json={"email": email, "role": role}, headers=H(admin_token))
    assert r.status_code == 201, r.text
    r = client.post("/invitations/accept", json={"token": outbox[-1]["plain_token"], "name": role.title(), "password": PW})
    assert r.status_code == 200, r.text
    return r.json()


@pytest.fixture()
def org(client, outbox):
    owner = signup(client, "Acme", "owner@acme.example.com")
    dev = join(client, owner["access_token"], outbox, "dev@acme.example.com", "developer")
    viewer = join(client, owner["access_token"], outbox, "viewer@acme.example.com", "viewer")
    return {
        "id": owner["organization_id"],
        "admin": owner, "developer": dev, "viewer": viewer,
        "h": H(owner["access_token"]),
        "dev_h": H(dev["access_token"]),
        "viewer_h": H(viewer["access_token"]),
    }


@pytest.fixture()
def other(client):
    owner = signup(client, "Rival", "owner@rival.example.com")
    return {"id": owner["organization_id"], "h": H(owner["access_token"])}


@pytest.fixture(autouse=True)
def _no_ai(monkeypatch):
    async def _noop(db, ticket_id, **_kwargs):
        return {}
    monkeypatch.setattr("app.services.widget_service.run_ai_on_ticket", _noop)


def cust(client, h, email, **extra) -> dict:
    r = client.post("/customers", json={"email": email, **extra}, headers=h)
    assert r.status_code == 201, r.text
    return r.json()


def ticket(client, h, **extra) -> dict:
    r = client.post("/tickets", json={"title": "Help", "message": "Broken", **extra}, headers=h)
    assert r.status_code == 201, r.text
    return r.json()


def api_key(client, org, env="production", scopes=("customers:read", "customers:write", "tickets:read",
                                                   "tickets:write"), name="k") -> str:
    r = client.post("/api-keys", json={"name": name, "environment": env, "scopes": list(scopes)}, headers=org["h"])
    assert r.status_code == 201, r.text
    return r.json()["key"]


def widget_key(client, h) -> str:
    r = client.post("/settings/widget", json={"name": "Site"}, headers=h)
    assert r.status_code == 201, r.text
    return r.json()["key"]


def widget_ticket(client, key, email, name="Visitor") -> dict:
    r = client.post("/widget/tickets", json={"name": name, "email": email, "message": "Need help"},
                    headers={"X-Widget-Key": key})
    assert r.status_code == 201, r.text
    return r.json()


def get(client, h, cid) -> dict:
    r = client.get(f"/customers/{cid}", headers=h)
    assert r.status_code == 200, r.text
    return r.json()


def audits(session_factory, org_id, action=None):
    from app.models.audit import AuditLogORM

    async def _q():
        async with session_factory() as db:
            q = select(AuditLogORM).where(AuditLogORM.organization_id == org_id)
            if action:
                q = q.where(AuditLogORM.action == action)
            return (await db.execute(q)).scalars().all()
    return run(_q())


def db_update(session_factory, model, row_id, **values):
    async def _u():
        async with session_factory() as db:
            row = await db.get(model, row_id)
            for k, v in values.items():
                setattr(row, k, v)
            await db.commit()
    run(_u())


# ══════════════════════════════════════════════════════════════════════════════
# Identity
# ══════════════════════════════════════════════════════════════════════════════

def test_portal_create_normalises_email_and_refuses_duplicates(client, org):
    c = cust(client, org["h"], "  Alice@Example.COM ")
    assert c["email"] == "alice@example.com" and c["name"] == "alice"
    assert c["status"] == "active" and c["environment"] == "production"
    assert c["ticket_count"] == 0 and c["last_ticket_at"] is None

    r = client.post("/customers", json={"email": "ALICE@example.com", "name": "Other"}, headers=org["h"])
    assert r.status_code == 409 and code(r) == "customer_exists"
    assert r.json()["detail"]["customer_id"] == c["id"]


@pytest.mark.parametrize("body,expected", [
    ({"email": "not-an-email"}, "invalid_email"),
    ({"email": ""}, "validation_error"),
    ({"email": "a@b.io", "name": "x" * 201}, "validation_error"),
    ({"email": "a@b.io", "company": "x" * 201}, "validation_error"),
    ({"email": "a@b.io", "external_id": "x" * 256}, "validation_error"),
    ({"email": "a@b.io", "metadata": {"blob": "x" * (16 * 1024)}}, "validation_error"),
    ({"email": "a@b.io", "metadata": ["not", "an", "object"]}, "validation_error"),
    ({"email": "a@b.io", "environment": "staging"}, "validation_error"),
])
def test_invalid_input_is_422_with_envelope(client, org, body, expected):
    r = client.post("/customers", json=body, headers=org["h"])
    assert r.status_code == 422, r.text
    assert code(r) == expected


def test_external_id_uniqueness_and_matching_order(client, org):
    a = cust(client, org["h"], "a@x.io", external_id=" EXT-1 ")
    assert a["external_id"] == "EXT-1"
    r = client.post("/customers", json={"email": "other@x.io", "external_id": "EXT-1"}, headers=org["h"])
    assert r.status_code == 409 and code(r) == "customer_exists" and r.json()["detail"]["customer_id"] == a["id"]
    b = cust(client, org["h"], "b@x.io")

    key = api_key(client, org)
    # external_id matches first: unknown email + known external_id → the existing customer (no overwrite)
    r = client.post("/v1/customers", json={"email": "new@x.io", "external_id": "EXT-1"}, headers=K(key))
    assert r.status_code == 200 and r.json()["id"] == a["id"] and r.json()["email"] == "a@x.io"
    # external_id on A, email on B → conflict, never a silent merge
    r = client.post("/v1/customers", json={"email": "b@x.io", "external_id": "EXT-1"}, headers=K(key))
    assert r.status_code == 409 and code(r) == "customer_identity_conflict"
    # email on B, B has no external_id → the empty field is filled
    r = client.post("/v1/customers", json={"email": "b@x.io", "external_id": "EXT-2", "company": "Bee"}, headers=K(key))
    assert r.status_code == 200 and r.json()["id"] == b["id"]
    assert r.json()["external_id"] == "EXT-2" and r.json()["company"] == "Bee"
    # email on B, B has a different external_id → conflict
    r = client.post("/v1/customers", json={"email": "b@x.io", "external_id": "EXT-3"}, headers=K(key))
    assert r.status_code == 409 and code(r) == "customer_identity_conflict"


def test_test_and_production_customers_are_separate(client, org):
    prod = cust(client, org["h"], "same@x.io")
    test = cust(client, org["h"], "same@x.io", environment="test")
    assert prod["id"] != test["id"] and test["environment"] == "test"
    ids = [c["id"] for c in client.get("/customers", headers=org["h"]).json()["items"]]
    assert ids == [prod["id"]]
    ids = [c["id"] for c in client.get("/customers?environment=test", headers=org["h"]).json()["items"]]
    assert ids == [test["id"]]


# ══════════════════════════════════════════════════════════════════════════════
# Entry points
# ══════════════════════════════════════════════════════════════════════════════

def test_widget_reuses_customer_never_overwrites_and_marks_identity_unverified(client, org):
    c = cust(client, org["h"], "jane@x.io", name="Jane Official", company="Acme")
    w = widget_ticket(client, widget_key(client, org["h"]), " JANE@x.io ", name="Somebody Else")
    t = client.get(f"/tickets/{w['ticket_id']}", headers=org["h"]).json()
    assert t["customer_id"] == c["id"]
    after = get(client, org["h"], c["id"])
    assert after["name"] == "Jane Official" and after["company"] == "Acme"
    first = client.get(f"/tickets/{w['ticket_id']}/timeline", headers=org["h"]).json()[0]
    assert first["event_type"] == "ticket_created" and first["metadata"]["identity_verified"] is False


@pytest.fixture()
def integration(org, session_factory):
    async def _create():
        async with session_factory() as db:
            from app.services.email_service import store_integration
            return await store_integration(db, org["id"], "gmail", "support@acme.example.com",
                                           {"access_token": "a", "refresh_token": "r", "expires_in": 36000})
    return run(_create())


def ingest(session_factory, integration, provider, msg_id, from_email, from_name):
    from app.services import email_service

    async def _go():
        async with session_factory() as db:
            integ = await db.get(type(integration), integration.id)
            return await email_service.ingest_inbound_email(
                db, integ, provider=provider, message_id=msg_id, thread_id=f"th-{msg_id}",
                from_email=from_email, from_name=from_name, subject="Hello", body="Body",
            )
    return run(_go())


def test_email_channels_reuse_customer_and_parse_display_names(client, org, integration, session_factory):
    from app.services.email_service import _display_name, _parse_email

    c = cust(client, org["h"], "carol@x.io", name="Carol Official")
    assert ingest(session_factory, integration, "email_gmail", "g1", "Carol@X.io", "Carol From Gmail")
    assert ingest(session_factory, integration, "email_outlook", "o1", "carol@x.io", "Carol From Outlook")
    linked = client.get(f"/customers/{c['id']}/tickets", headers=org["h"]).json()
    assert linked["total"] == 2
    assert get(client, org["h"], c["id"])["name"] == "Carol Official"

    header = '"Doe, Jane" <Jane.Doe@Example.com>'
    assert _display_name(header) == "Doe, Jane" and _parse_email(header) == "jane.doe@example.com"
    assert _display_name("bare@example.com") == ""
    assert ingest(session_factory, integration, "email_gmail", "g2", _parse_email(header), _display_name(header))
    assert ingest(session_factory, integration, "email_gmail", "g3", "bare@example.com", _display_name("bare@example.com"))
    names = {c["email"]: c["name"] for c in client.get("/customers", headers=org["h"]).json()["items"]}
    assert names["jane.doe@example.com"] == "Doe, Jane" and names["bare@example.com"] == "bare"
    assert all("<" not in n for n in names.values())


def test_email_from_invalid_address_is_recorded_not_retried(client, org, integration, session_factory):
    from app.models.email import EmailMessageORM
    assert ingest(session_factory, integration, "email_gmail", "bad1", "not an address", "X") is False

    async def _q():
        async with session_factory() as db:
            return (await db.execute(select(EmailMessageORM).where(EmailMessageORM.provider_message_id == "bad1"))).scalars().all()
    rows = run(_q())
    assert len(rows) == 1 and rows[0].ticket_id is None


def test_archived_customer_is_reactivated_by_contact(client, org, session_factory):
    c = cust(client, org["h"], "arch@x.io")
    assert client.post(f"/customers/{c['id']}/archive", headers=org["h"]).json()["status"] == "archived"
    w = widget_ticket(client, widget_key(client, org["h"]), "arch@x.io")
    assert client.get(f"/tickets/{w['ticket_id']}", headers=org["h"]).json()["customer_id"] == c["id"]
    after = get(client, org["h"], c["id"])
    assert after["status"] == "active" and after["archived_at"] is None
    [entry] = audits(session_factory, org["id"], "customer.reactivated")
    assert entry.resource_id == c["id"] and entry.metadata_json["source"] == "widget"


def test_erased_email_creates_a_new_customer(client, org):
    c = cust(client, org["h"], "gone@x.io")
    assert client.delete(f"/customers/{c['id']}", headers=org["h"]).status_code == 204
    w = widget_ticket(client, widget_key(client, org["h"]), "gone@x.io")
    new_id = client.get(f"/tickets/{w['ticket_id']}", headers=org["h"]).json()["customer_id"]
    assert new_id and new_id != c["id"]
    assert get(client, org["h"], new_id)["email"] == "gone@x.io"


def test_merged_customer_resolves_to_its_target(client, org):
    target, source = cust(client, org["h"], "t@x.io"), cust(client, org["h"], "s@x.io")
    assert client.post(f"/customers/{target['id']}/merge", json={"source_customer_id": source["id"]},
                       headers=org["h"]).status_code == 200
    assert ticket(client, org["h"], customer_id=source["id"])["customer_id"] == target["id"]
    w = widget_ticket(client, widget_key(client, org["h"]), "s@x.io")
    assert client.get(f"/tickets/{w['ticket_id']}", headers=org["h"]).json()["customer_id"] == target["id"]
    key = api_key(client, org)
    r = client.post("/v1/customers", json={"email": "s@x.io"}, headers=K(key))
    assert r.status_code == 200 and r.json()["id"] == target["id"]
    # the merged id keeps answering
    old = get(client, org["h"], source["id"])
    assert old["status"] == "merged" and old["merged_into_id"] == target["id"]


# ══════════════════════════════════════════════════════════════════════════════
# Ticket linking
# ══════════════════════════════════════════════════════════════════════════════

def test_portal_ticket_customer_link(client, org, other):
    mine = cust(client, org["h"], "mine@x.io")
    theirs = cust(client, other["h"], "theirs@x.io")
    test_env = cust(client, org["h"], "mine@x.io", environment="test")
    assert ticket(client, org["h"], customer_id=mine["id"])["customer_id"] == mine["id"]
    for bad in (theirs["id"], test_env["id"], "CUS-NOPE"):
        r = client.post("/tickets", json={"title": "t", "message": "m", "customer_id": bad}, headers=org["h"])
        assert r.status_code == 422 and code(r) == "invalid_customer", bad
    erased = cust(client, org["h"], "erased@x.io")
    client.delete(f"/customers/{erased['id']}", headers=org["h"])
    r = client.post("/tickets", json={"title": "t", "message": "m", "customer_id": erased["id"]}, headers=org["h"])
    assert r.status_code == 422 and code(r) == "invalid_customer"
    assert ticket(client, org["h"])["customer_id"] is None  # unlinked tickets are allowed


def test_v1_ticket_customer_object_uses_key_environment(client, org):
    test_key = api_key(client, org, env="test", name="t")
    live_key = api_key(client, org, name="l")
    body = {"title": "t", "message": "m", "customer": {"email": "Api@X.io", "name": "Api", "external_id": "E-9"}}
    t_test = client.post("/v1/tickets", json=body, headers=K(test_key)).json()
    t_live = client.post("/v1/tickets", json=body, headers=K(live_key)).json()
    assert t_test["customer_id"] and t_live["customer_id"] and t_test["customer_id"] != t_live["customer_id"]
    c_test = get(client, org["h"], t_test["customer_id"])
    assert c_test["environment"] == "test" and c_test["email"] == "api@x.io" and c_test["external_id"] == "E-9"

    # customer_id must be in the key's environment and organization
    r = client.post("/v1/tickets", json={"title": "t", "message": "m", "customer_id": t_live["customer_id"]},
                    headers=K(test_key))
    assert r.status_code == 422 and code(r) == "invalid_customer"
    r = client.post("/v1/tickets", json={"title": "t", "message": "m", "customer_id": t_live["customer_id"]},
                    headers=K(live_key))
    assert r.status_code == 201 and r.json()["customer_id"] == t_live["customer_id"]
    r = client.post("/v1/tickets", json={"title": "t", "message": "m", "customer_id": t_live["customer_id"],
                                         "customer": {"email": "x@x.io"}}, headers=K(live_key))
    assert r.status_code == 422
    # the doc 14 shorthand still works
    r = client.post("/v1/tickets", json={"title": "t", "message": "m", "customer_email": "api@x.io"},
                    headers=K(live_key))
    assert r.status_code == 201 and r.json()["customer_id"] == t_live["customer_id"]


def test_patch_ticket_customer(client, org, other):
    a, b = cust(client, org["h"], "a@x.io"), cust(client, org["h"], "b@x.io")
    t = ticket(client, org["h"], customer_id=a["id"])
    r = client.patch(f"/tickets/{t['id']}", json={"customer_id": b["id"]}, headers=org["dev_h"])
    assert r.status_code == 200 and r.json()["customer_id"] == b["id"]
    ev = client.get(f"/tickets/{t['id']}/timeline", headers=org["h"]).json()[-1]
    assert (ev["event_type"], ev["old_value"], ev["new_value"]) == ("customer_changed", a["id"], b["id"])
    assert ev["actor_user_id"] == org["developer"]["user_id"]
    r = client.patch(f"/tickets/{t['id']}", json={"customer_id": cust(client, other["h"], "z@x.io")["id"]},
                     headers=org["h"])
    assert r.status_code == 422 and code(r) == "invalid_customer"
    r = client.patch(f"/tickets/{t['id']}", json={"customer_id": None}, headers=org["h"])
    assert r.status_code == 200 and r.json()["customer_id"] is None
    assert client.patch(f"/tickets/{t['id']}", json={"customer_id": a["id"]}, headers=org["viewer_h"]).status_code == 403


# ══════════════════════════════════════════════════════════════════════════════
# Lifecycle
# ══════════════════════════════════════════════════════════════════════════════

def test_update_rules_and_email_change_audit(client, org, session_factory):
    a = cust(client, org["h"], "a@x.io", external_id="A")
    b = cust(client, org["h"], "b@x.io", external_id="B")
    r = client.patch(f"/customers/{a['id']}", json={"email": "B@x.io"}, headers=org["h"])
    assert r.status_code == 409 and code(r) == "customer_exists" and r.json()["detail"]["customer_id"] == b["id"]
    r = client.patch(f"/customers/{a['id']}", json={"external_id": "B"}, headers=org["h"])
    assert r.status_code == 409 and code(r) == "customer_exists"
    r = client.patch(f"/customers/{a['id']}", json={"email": "bad"}, headers=org["h"])
    assert r.status_code == 422 and code(r) == "invalid_email"

    r = client.patch(f"/customers/{a['id']}", json={
        "email": " New@X.io ", "name": "  Alice   Smith ", "company": "Acme", "metadata": {"plan": "pro"},
        "external_id": None,
    }, headers=org["dev_h"])
    assert r.status_code == 200, r.text
    got = r.json()
    assert (got["email"], got["name"], got["company"], got["metadata"], got["external_id"]) == \
        ("new@x.io", "Alice Smith", "Acme", {"plan": "pro"}, None)
    [entry] = audits(session_factory, org["id"], "customer.email_changed")
    assert "a@x.io" not in str(entry.metadata_json) and "new@x.io" not in str(entry.metadata_json)
    assert entry.metadata_json["old_email_fingerprint"] and entry.metadata_json["new_email_fingerprint"]
    assert entry.actor_user_id == org["developer"]["user_id"]
    # the freed email can be used again
    cust(client, org["h"], "a@x.io")


def test_merge_moves_history_and_is_idempotent(client, org, session_factory):
    target = cust(client, org["h"], "t@x.io", name="Target")
    source = cust(client, org["h"], "s@x.io", name="Source", company="SourceCo", external_id="S-1",
                  metadata={"a": 1, "shared": "source"})
    db_update_meta = {"shared": "target"}
    client.patch(f"/customers/{target['id']}", json={"metadata": db_update_meta}, headers=org["h"])
    key = widget_key(client, org["h"])
    w = widget_ticket(client, key, "s@x.io")
    t2 = ticket(client, org["h"], customer_id=source["id"])

    r = client.post(f"/customers/{target['id']}/merge", json={"source_customer_id": source["id"]}, headers=org["h"])
    assert r.status_code == 200, r.text
    merged = r.json()
    assert merged["merge"]["tickets_moved"] == 2 and merged["merge"]["messages_moved"] >= 1
    assert merged["name"] == "Target"                            # target keeps its fields
    assert merged["company"] == "SourceCo" and merged["external_id"] == "S-1"   # empty ones filled
    assert merged["metadata"] == {"a": 1, "shared": "target"}
    assert merged["ticket_count"] == 2
    for tid in (w["ticket_id"], t2["id"]):
        assert client.get(f"/tickets/{tid}", headers=org["h"]).json()["customer_id"] == target["id"]
    msgs = client.get(f"/tickets/{w['ticket_id']}/messages", headers=org["h"]).json()
    assert all(m["sender_customer_id"] == target["id"] for m in msgs if m["sender_type"] == "customer")
    src = get(client, org["h"], source["id"])
    assert src["status"] == "merged" and src["merged_into_id"] == target["id"]

    again = client.post(f"/customers/{target['id']}/merge", json={"source_customer_id": source["id"]}, headers=org["h"])
    assert again.status_code == 200 and again.json()["merge"]["already_merged"] is True
    assert len(audits(session_factory, org["id"], "customer.merged")) == 1

    # chains stay one hop: merging the target elsewhere re-points the old source
    final = cust(client, org["h"], "final@x.io")
    client.post(f"/customers/{final['id']}/merge", json={"source_customer_id": target["id"]}, headers=org["h"])
    assert get(client, org["h"], source["id"])["merged_into_id"] == final["id"]


def test_merge_refusals(client, org, other):
    a, b = cust(client, org["h"], "a@x.io"), cust(client, org["h"], "b@x.io")
    t = cust(client, org["h"], "a@x.io", environment="test")
    foreign = cust(client, other["h"], "f@x.io")

    def merge(target, source, h=org["h"]):
        return client.post(f"/customers/{target}/merge", json={"source_customer_id": source}, headers=h)

    r = merge(a["id"], a["id"])
    assert r.status_code == 422 and code(r) == "invalid_merge"
    r = merge(a["id"], t["id"])
    assert r.status_code == 422 and code(r) == "invalid_merge"
    assert merge(a["id"], foreign["id"]).status_code == 404
    assert merge(foreign["id"], a["id"]).status_code == 404
    assert merge(a["id"], b["id"], h=org["dev_h"]).status_code == 403
    assert merge(a["id"], b["id"]).status_code == 200
    c = cust(client, org["h"], "c@x.io")
    r = merge(c["id"], b["id"])  # b is already merged into a
    assert r.status_code == 409 and code(r) == "customer_merged" and r.json()["detail"]["merged_into_id"] == a["id"]
    r = client.patch(f"/customers/{b['id']}", json={"name": "x"}, headers=org["h"])
    assert r.status_code == 409 and code(r) == "customer_merged"


def test_archive_hides_from_default_list(client, org):
    a, b = cust(client, org["h"], "a@x.io"), cust(client, org["h"], "b@x.io")
    t = ticket(client, org["h"], customer_id=a["id"])
    r = client.post(f"/customers/{a['id']}/archive", headers=org["dev_h"])
    assert r.status_code == 200 and r.json()["status"] == "archived" and r.json()["archived_at"]
    ids = lambda q="": [c["id"] for c in client.get(f"/customers{q}", headers=org["h"]).json()["items"]]  # noqa: E731
    assert ids() == [b["id"]]
    assert ids("?status=archived") == [a["id"]]
    assert set(ids("?status=all")) == {a["id"], b["id"]}
    assert client.get(f"/tickets/{t['id']}", headers=org["h"]).json()["customer_id"] == a["id"]
    assert client.post(f"/customers/{a['id']}/unarchive", headers=org["h"]).json()["status"] == "active"
    assert client.post(f"/customers/{a['id']}/archive", headers=org["viewer_h"]).status_code == 403


def test_erase_clears_personal_data_keeps_history(client, org, session_factory):
    c = cust(client, org["h"], "erase.me@x.io", name="Erin", company="Co", external_id="E-1", metadata={"k": "v"})
    dup = cust(client, org["h"], "erin.old@x.io", name="Erin Old")
    client.post(f"/customers/{c['id']}/merge", json={"source_customer_id": dup["id"]}, headers=org["h"])
    t = ticket(client, org["h"], customer_id=c["id"])

    assert client.delete(f"/customers/{c['id']}", headers=org["dev_h"]).status_code == 403
    assert client.delete(f"/customers/{c['id']}", headers=org["h"]).status_code == 204
    got = get(client, org["h"], c["id"])
    assert got["status"] == "erased" and got["erased_at"]
    assert got["name"] == cp.ERASED_NAME and got["email"] == cp.erased_email(c["id"])
    assert (got["company"], got["external_id"], got["metadata"]) == (None, None, None)
    assert got["ticket_count"] == 1
    assert client.get(f"/tickets/{t['id']}", headers=org["h"]).json()["customer_id"] == c["id"]
    gone_dup = get(client, org["h"], dup["id"])
    assert gone_dup["status"] == "erased" and gone_dup["email"] != "erin.old@x.io"

    assert client.delete(f"/customers/{c['id']}", headers=org["h"]).status_code == 204  # repeat
    [entry] = audits(session_factory, org["id"], "customer.erased")
    assert "erase.me@x.io" not in str(entry.metadata_json) and entry.metadata_json["merged_records_erased"] == 1
    r = client.patch(f"/customers/{c['id']}", json={"name": "Back"}, headers=org["h"])
    assert r.status_code == 409 and code(r) == "customer_erased"
    assert client.post(f"/customers/{c['id']}/archive", headers=org["h"]).status_code == 409


def test_closure_purge_erases_customers(client, org, other, session_factory):
    from app.models.org import OrganizationORM
    from app.services import customer_service

    a, b = cust(client, org["h"], "a@x.io"), cust(client, org["h"], "b@x.io", environment="test")
    keep = cust(client, other["h"], "keep@x.io")
    when = utc_now() - timedelta(days=31)
    # Doc 20: purges act on finalized closures (status closed).
    db_update(session_factory, OrganizationORM, org["id"], status="closed", suspended_at=when,
              closure_requested_at=when, closed_at=when)

    async def _purge():
        async with session_factory() as db:
            return await customer_service.erase_closed_organizations(db)
    assert run(_purge()) == {"organizations": 1, "customers_erased": 2}
    assert run(_purge()) == {"organizations": 0, "customers_erased": 0}

    async def _rows():
        from app.models.customer import CustomerORM
        async with session_factory() as db:
            return {c.id: c for c in (await db.execute(select(CustomerORM))).scalars().all()}
    rows = run(_rows())
    assert rows[a["id"]].status == rows[b["id"]].status == "erased"
    assert rows[a["id"]].email == cp.erased_email(a["id"])
    assert rows[keep["id"]].status == "active"
    assert audits(session_factory, org["id"], "customers.organization_erased")


# ══════════════════════════════════════════════════════════════════════════════
# Lists
# ══════════════════════════════════════════════════════════════════════════════

def test_list_pagination_search_sort_and_counts(client, org):
    created = [cust(client, org["h"], f"user{i:02d}@x.io", name=f"Name {chr(90 - i)}",
                    company="Globex" if i == 3 else None, external_id=f"ext-{i}") for i in range(12)]
    r = client.get("/customers?page_size=5&page=3", headers=org["h"]).json()
    assert (r["total"], r["page"], r["page_size"], r["pages"], len(r["items"])) == (12, 3, 5, 3, 2)
    assert client.get("/customers", headers=org["h"]).json()["page_size"] == 25
    newest_first = [c["id"] for c in client.get("/customers?page_size=100", headers=org["h"]).json()["items"]]
    assert newest_first == [c["id"] for c in reversed(created)]
    oldest_first = [c["id"] for c in client.get("/customers?page_size=100&sort=created_at_asc", headers=org["h"]).json()["items"]]
    assert oldest_first == [c["id"] for c in created]
    names = [c["name"] for c in client.get("/customers?page_size=100&sort=name_asc", headers=org["h"]).json()["items"]]
    assert names == sorted(names)

    for term, expected in (("globex", created[3]["id"]), ("EXT-7", created[7]["id"]), ("user05", created[5]["id"])):
        items = client.get(f"/customers?search={term}", headers=org["h"]).json()["items"]
        assert [c["id"] for c in items] == [expected], term

    for bad in ("page_size=101", "page_size=0", "page=0", f"search={'x' * 201}", "sort=random", "status=deleted"):
        r = client.get(f"/customers?{bad}", headers=org["h"])
        assert r.status_code == 422 and code(r) == "validation_error", bad

    ticket(client, org["h"], customer_id=created[0]["id"])
    t2 = ticket(client, org["h"], customer_id=created[0]["id"])
    row = next(c for c in client.get("/customers?page_size=100", headers=org["h"]).json()["items"]
               if c["id"] == created[0]["id"])
    assert row["ticket_count"] == 2 and row["last_ticket_at"].startswith(t2["created_at"][:19])


def test_customer_tickets_and_timeline_are_paginated(client, org):
    c = cust(client, org["h"], "busy@x.io")
    ids = [ticket(client, org["h"], customer_id=c["id"])["id"] for _ in range(7)]
    page = client.get(f"/customers/{c['id']}/tickets?page_size=3&page=3", headers=org["h"]).json()
    assert (page["total"], page["pages"], [t["id"] for t in page["items"]]) == (7, 3, [ids[0]])
    for t in ids[:2]:
        client.post(f"/tickets/{t}/resolve", headers=org["h"])
    tl = client.get(f"/customers/{c['id']}/timeline?page_size=4", headers=org["h"]).json()
    assert tl["total"] == 9 and len(tl["items"]) == 4 and tl["pages"] == 3
    assert tl["items"][0]["event_type"] == "ticket_resolved"
    assert client.get(f"/customers/{c['id']}/timeline?page_size=101", headers=org["h"]).status_code == 422


# ══════════════════════════════════════════════════════════════════════════════
# Permissions
# ══════════════════════════════════════════════════════════════════════════════

def test_role_permissions(client, org):
    c = cust(client, org["h"], "p@x.io")
    v, d = org["viewer_h"], org["dev_h"]
    for path in ("/customers", f"/customers/{c['id']}", f"/customers/{c['id']}/tickets", f"/customers/{c['id']}/timeline"):
        assert client.get(path, headers=v).status_code == 200, path
    assert client.post("/customers", json={"email": "v@x.io"}, headers=v).status_code == 403
    assert client.patch(f"/customers/{c['id']}", json={"name": "x"}, headers=v).status_code == 403
    assert client.post(f"/customers/{c['id']}/archive", headers=v).status_code == 403
    assert client.delete(f"/customers/{c['id']}", headers=v).status_code == 403

    assert client.post("/customers", json={"email": "d@x.io"}, headers=d).status_code == 201
    assert client.patch(f"/customers/{c['id']}", json={"name": "Dev edit"}, headers=d).status_code == 200
    other_c = cust(client, org["h"], "o@x.io")
    assert client.post(f"/customers/{c['id']}/merge", json={"source_customer_id": other_c["id"]}, headers=d).status_code == 403
    assert client.delete(f"/customers/{c['id']}", headers=d).status_code == 403
    assert client.post(f"/customers/{c['id']}/merge", json={"source_customer_id": other_c["id"]}, headers=org["h"]).status_code == 200
    assert client.delete(f"/customers/{c['id']}", headers=org["h"]).status_code == 204


# ══════════════════════════════════════════════════════════════════════════════
# /v1 customers
# ══════════════════════════════════════════════════════════════════════════════

def test_v1_scopes_enforced(client, org):
    read_only = api_key(client, org, scopes=("customers:read",), name="r")
    tickets_only = api_key(client, org, scopes=("tickets:read",), name="t")
    assert client.get("/v1/customers", headers=K(tickets_only)).status_code == 403
    assert client.get("/v1/customers", headers=K(read_only)).status_code == 200
    r = client.post("/v1/customers", json={"email": "x@x.io"}, headers=K(read_only))
    assert r.status_code == 403
    assert client.patch("/v1/customers/CUS-X", json={"name": "x"}, headers=K(read_only)).status_code == 403


def test_v1_crud_in_key_organization_and_environment(client, org, other):
    live, test = api_key(client, org, name="l"), api_key(client, org, env="test", name="t")
    r = client.post("/v1/customers", json={"email": " V1@X.io ", "name": "V One", "external_id": "V-1",
                                           "metadata": {"tier": "gold"}}, headers=K(live))
    assert r.status_code == 201, r.text
    c = r.json()
    assert c["environment"] == "production" and c["email"] == "v1@x.io" and "organization_id" not in c
    again = client.post("/v1/customers", json={"email": "v1@x.io", "name": "Different"}, headers=K(live))
    assert again.status_code == 200 and again.json()["id"] == c["id"] and again.json()["name"] == "V One"

    assert client.get(f"/v1/customers/{c['id']}", headers=K(live)).status_code == 200
    assert client.get(f"/v1/customers/{c['id']}", headers=K(test)).status_code == 404
    assert client.patch(f"/v1/customers/{c['id']}", json={"name": "x"}, headers=K(test)).status_code == 404
    listed = client.get("/v1/customers?external_id=V-1", headers=K(live)).json()
    assert [x["id"] for x in listed["items"]] == [c["id"]]
    assert client.get("/v1/customers", headers=K(test)).json()["total"] == 0

    r = client.patch(f"/v1/customers/{c['id']}", json={"company": "Initech"}, headers=K(live))
    assert r.status_code == 200 and r.json()["company"] == "Initech"
    r = client.post("/v1/customers", json={"email": "bad"}, headers=K(live))
    assert r.status_code == 422 and code(r) == "invalid_email"

    theirs = cust(client, other["h"], "theirs@x.io")
    assert client.get(f"/v1/customers/{theirs['id']}", headers=K(live)).status_code == 404
    assert client.patch(f"/v1/customers/{theirs['id']}", json={"name": "x"}, headers=K(live)).status_code == 404
    # no merge or erase over the API
    assert client.post(f"/v1/customers/{c['id']}/merge", json={"source_customer_id": "x"}, headers=K(live)).status_code in (404, 405)
    assert client.delete(f"/v1/customers/{c['id']}", headers=K(live)).status_code in (404, 405)


def test_v1_customer_requests_are_logged(client, org, session_factory):
    from app.models.api_request_log import ApiRequestLogORM
    live = api_key(client, org)
    client.post("/v1/customers", json={"email": "log@x.io"}, headers=K(live))
    client.get("/v1/customers/CUS-NOPE", headers=K(live))

    async def _q():
        async with session_factory() as db:
            return (await db.execute(select(ApiRequestLogORM).where(ApiRequestLogORM.path.like("/v1/customers%")))).scalars().all()
    rows = {(r.method, r.status_code, r.error_code) for r in run(_q())}
    assert ("POST", 201, None) in rows and ("GET", 404, "customer_not_found") in rows


# ══════════════════════════════════════════════════════════════════════════════
# Isolation
# ══════════════════════════════════════════════════════════════════════════════

def test_every_customer_endpoint_hides_other_organizations(client, org, other):
    theirs = cust(client, other["h"], "secret@rival.io", name="Secret")
    mine = cust(client, org["h"], "mine@x.io")
    cid = theirs["id"]
    calls = [
        ("get", f"/customers/{cid}", None), ("patch", f"/customers/{cid}", {"name": "x"}),
        ("get", f"/customers/{cid}/tickets", None), ("get", f"/customers/{cid}/timeline", None),
        ("post", f"/customers/{cid}/archive", None), ("post", f"/customers/{cid}/unarchive", None),
        ("delete", f"/customers/{cid}", None),
        ("post", f"/customers/{cid}/merge", {"source_customer_id": mine["id"]}),
        ("post", f"/customers/{mine['id']}/merge", {"source_customer_id": cid}),
    ]
    for method, url, body in calls:
        kwargs = {"json": body} if body is not None else {}
        r = getattr(client, method)(url, headers=org["h"], **kwargs)
        assert r.status_code == 404, (method, url, r.status_code)
    assert all(c["id"] != cid for c in client.get("/customers?status=all", headers=org["h"]).json()["items"])
    assert client.get("/customers?search=secret", headers=org["h"]).json()["total"] == 0
    still = get(client, other["h"], cid)
    assert still["status"] == "active" and still["name"] == "Secret"
