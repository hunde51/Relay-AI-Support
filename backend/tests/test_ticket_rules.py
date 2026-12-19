"""Ticket business rules (doc 14).

End-to-end through the HTTP API (portal, /v1, widget) and the email ingest
service: state machine and timestamps, assignment, sender identity and message
side effects, email threading and delivery, creation limits / quota /
idempotency, actors on timeline events, webhook staging, SLA and escalation,
tenant isolation.
"""
from __future__ import annotations

import asyncio
from datetime import timedelta
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from app.core import ticket_policy as tp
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
    }


@pytest.fixture()
def webhooks(monkeypatch):
    """Capture dispatched webhook deliveries (never sent over the network)."""
    dispatched: list[list[str]] = []

    async def _dispatch(db, ids):
        dispatched.append(list(ids))

    monkeypatch.setattr("app.services.webhook_service.dispatch_deliveries", _dispatch)
    return dispatched


@pytest.fixture(autouse=True)
def _no_ai(monkeypatch):
    async def _noop(db, ticket_id, **_kwargs):
        return {}
    monkeypatch.setattr("app.services.widget_service.run_ai_on_ticket", _noop)


def new(client, headers, **body) -> dict:
    r = client.post("/tickets", json={"title": "Help", "message": "Something broke", **body}, headers=headers)
    assert r.status_code == 201, r.text
    return r.json()


def db_update(session_factory, model, row_id, **values):
    async def _u():
        async with session_factory() as db:
            row = await db.get(model, row_id)
            for k, v in values.items():
                setattr(row, k, v)
            await db.commit()
    run(_u())


def db_rows(session_factory, model, *where):
    async def _q():
        async with session_factory() as db:
            return (await db.execute(select(model).where(*where))).scalars().all()
    return run(_q())


def timeline(client, h, tid) -> list[dict]:
    r = client.get(f"/tickets/{tid}/timeline", headers=h)
    assert r.status_code == 200
    return r.json()


def widget_key(client, h) -> str:
    r = client.post("/settings/widget", json={"name": "Site"}, headers=h)
    assert r.status_code == 201, r.text
    return r.json()["key"]


def widget_ticket(client, key, email="Jane@Example.com", message="Need help") -> dict:
    r = client.post("/widget/tickets", json={"name": "Jane", "email": email, "message": message},
                    headers={"X-Widget-Key": key})
    assert r.status_code == 201, r.text
    return r.json()


def api_key(client, org, env="production", scopes=("tickets:read", "tickets:write"), name="k") -> str:
    r = client.post("/api-keys", json={"name": name, "environment": env, "scopes": list(scopes)}, headers=org["h"])
    assert r.status_code == 201, r.text
    return r.json()["key"]


def set_ticket_limit(session_factory, org_id, limit):
    from app.models.org import OrganizationSettingsORM

    async def _u():
        async with session_factory() as db:
            row = (await db.execute(select(OrganizationSettingsORM).where(
                OrganizationSettingsORM.organization_id == org_id))).scalar_one()
            row.monthly_ticket_limit = limit
            await db.commit()
    run(_u())


def tickets_created(session_factory, org_id) -> int:
    from app.models.usage import UsageRecordORM
    from app.services.usage_service import get_current_period
    rows = db_rows(session_factory, UsageRecordORM, UsageRecordORM.organization_id == org_id,
                   UsageRecordORM.period == get_current_period())
    return rows[0].tickets_created if rows else 0


# ══════════════════════════════════════════════════════════════════════════════
# Stage 2 — state machine and timestamps
# ══════════════════════════════════════════════════════════════════════════════

ALLOWED = {
    ("open", "in_progress"), ("open", "waiting_on_customer"), ("open", "resolved"), ("open", "closed"),
    ("in_progress", "open"), ("in_progress", "waiting_on_customer"), ("in_progress", "resolved"),
    ("in_progress", "closed"),
    ("waiting_on_customer", "open"), ("waiting_on_customer", "in_progress"),
    ("waiting_on_customer", "resolved"), ("waiting_on_customer", "closed"),
    ("resolved", "closed"), ("resolved", "open"), ("resolved", "in_progress"),
}


@pytest.mark.parametrize("old", tp.STATUSES)
def test_every_patch_transition(client, org, session_factory, old):
    from app.models.ticket import TicketORM
    for new_status in tp.STATUSES:
        t = new(client, org["h"])
        db_update(session_factory, TicketORM, t["id"], status=old,
                  resolved_at=utc_now() if old in ("resolved", "closed") else None,
                  closed_at=utc_now() if old == "closed" else None)
        before = len(timeline(client, org["h"], t["id"]))
        r = client.patch(f"/tickets/{t['id']}", json={"status": new_status}, headers=org["h"])
        if new_status == old:
            assert r.status_code == 200 and r.json()["status"] == old
            assert len(timeline(client, org["h"], t["id"])) == before, "no event for a no-op"
        elif (old, new_status) in ALLOWED:
            assert r.status_code == 200, (old, new_status, r.text)
            assert r.json()["status"] == new_status
        else:
            assert r.status_code == 409, (old, new_status)
            assert code(r) == "invalid_status_transition"
            body = r.json()["detail"]
            assert body["from"] == old and body["to"] == new_status


def test_timestamps_follow_status(client, org):
    t = new(client, org["h"])
    r = client.post(f"/tickets/{t['id']}/resolve", headers=org["h"]).json()
    assert r["status"] == "resolved" and r["resolved_at"] and not r["closed_at"]
    r = client.post(f"/tickets/{t['id']}/close", headers=org["h"]).json()
    assert r["status"] == "closed" and r["closed_at"] and r["resolved_at"]
    r = client.post(f"/tickets/{t['id']}/reopen", headers=org["h"]).json()
    assert r["status"] == "open" and r["resolved_at"] is None and r["closed_at"] is None
    events = [e["event_type"] for e in timeline(client, org["h"], t["id"])]
    assert events == ["ticket_created", "ticket_resolved", "ticket_closed", "ticket_reopened"]

    # PATCH and the dedicated endpoint give the same result
    t2 = new(client, org["h"])
    r = client.patch(f"/tickets/{t2['id']}", json={"status": "closed"}, headers=org["h"]).json()
    assert r["closed_at"] and r["resolved_at"]
    assert timeline(client, org["h"], t2["id"])[-1]["event_type"] == "ticket_closed"


def test_close_directly_from_open_sets_both_timestamps_and_patch_cannot_reopen(client, org):
    t = new(client, org["h"])
    client.post(f"/tickets/{t['id']}/close", headers=org["h"])
    r = client.patch(f"/tickets/{t['id']}", json={"status": "open"}, headers=org["h"])
    assert r.status_code == 409 and code(r) == "invalid_status_transition"
    for action in ("resolve", "close", "escalate"):
        r = client.post(f"/tickets/{t['id']}/{action}", headers=org["h"])
        assert r.status_code in (200, 409)
        if action != "close":  # close on closed is a same-status no-op
            assert r.status_code == 409, action


def test_reopen_window(client, org, session_factory):
    from app.models.ticket import TicketORM
    t = new(client, org["h"])
    client.post(f"/tickets/{t['id']}/close", headers=org["h"])
    db_update(session_factory, TicketORM, t["id"], closed_at=utc_now() - timedelta(days=31))
    r = client.post(f"/tickets/{t['id']}/reopen", headers=org["h"])
    assert r.status_code == 409 and code(r) == "ticket_closed_final"

    db_update(session_factory, TicketORM, t["id"], closed_at=utc_now() - timedelta(days=29))
    r = client.post(f"/tickets/{t['id']}/reopen", headers=H(org["developer"]["access_token"]))
    assert r.status_code == 200 and r.json()["status"] == "open"

    # an open ticket can't be "reopened"; viewers can't reopen at all
    r = client.post(f"/tickets/{t['id']}/reopen", headers=org["h"])
    assert r.status_code == 409 and code(r) == "invalid_status_transition"
    r = client.post(f"/tickets/{t['id']}/reopen", headers=H(org["viewer"]["access_token"]))
    assert r.status_code == 403


def test_resolved_reopens_through_patch(client, org):
    t = new(client, org["h"])
    client.post(f"/tickets/{t['id']}/resolve", headers=org["h"])
    r = client.patch(f"/tickets/{t['id']}", json={"status": "in_progress"}, headers=org["h"]).json()
    assert r["status"] == "in_progress" and r["resolved_at"] is None
    assert timeline(client, org["h"], t["id"])[-1]["event_type"] == "ticket_reopened"


def test_ai_status_change_obeys_state_machine(client, org, session_factory):
    """A change made as the AI goes through the same rules as a person's."""
    from app.core.ticket_policy import Actor
    from app.schemas.ticket import TicketUpdate
    from app.services import ticket_service

    def change(db, ticket_id, status, organization_id):
        return ticket_service.update_ticket(db, ticket_id, TicketUpdate(status=status),
                                            organization_id=organization_id, actor=Actor.ai(tool="ai_proposal"))
    t = new(client, org["h"])
    client.post(f"/tickets/{t['id']}/close", headers=org["h"])

    async def _go():
        async with session_factory() as db:
            return await change(db, t["id"], "in_progress", org["id"])
    with pytest.raises(tp.TicketRuleError) as exc:
        run(_go())
    assert exc.value.code == "invalid_status_transition"

    t2 = new(client, org["h"])
    async def _ok():
        async with session_factory() as db:
            return await change(db, t2["id"], "in_progress", org["id"])
    assert run(_ok()).status == "in_progress"
    ev = timeline(client, org["h"], t2["id"])[-1]
    assert ev["actor_type"] == "ai" and ev["metadata"]["tool"] == "ai_proposal"

    # another organization's id is invisible (organization-scoped load)
    async def _foreign():
        async with session_factory() as db:
            return await change(db, t2["id"], "open", "ORG-OTHER")
    with pytest.raises(tp.TicketRuleError) as exc:
        run(_foreign())
    assert exc.value.code == "ticket_not_found"


# ══════════════════════════════════════════════════════════════════════════════
# Stage 3 — assignment
# ══════════════════════════════════════════════════════════════════════════════

def test_assignee_rules(client, org, outbox):
    from app.models.ticket import TicketAssignmentORM
    t = new(client, org["h"])
    dev_id = org["developer"]["user_id"]

    r = client.post(f"/tickets/{t['id']}/assign", json={"assignee_id": dev_id}, headers=org["h"])
    assert r.status_code == 200 and r.json()["assignee_id"] == dev_id

    other = signup(client, "Other", "owner@other.example.com")
    for bad in (org["viewer"]["user_id"], other["user_id"], "USR-DOESNOTEXIST"):
        r = client.post(f"/tickets/{t['id']}/assign", json={"assignee_id": bad}, headers=org["h"])
        assert r.status_code == 422 and code(r) == "invalid_assignee", bad

    # assignable list: active admins and developers only
    ids = {m["id"] for m in client.get("/tickets/assignees", headers=org["h"]).json()}
    assert ids == {org["admin"]["user_id"], dev_id}
    assert client.get("/tickets/assignees", headers=H(org["viewer"]["access_token"])).status_code == 403

    # same assignee: no-op; unassign with null
    before = len(timeline(client, org["h"], t["id"]))
    client.post(f"/tickets/{t['id']}/assign", json={"assignee_id": dev_id}, headers=org["h"])
    assert len(timeline(client, org["h"], t["id"])) == before
    r = client.post(f"/tickets/{t['id']}/assign", json={"assignee_id": None}, headers=org["h"])
    assert r.status_code == 200 and r.json()["assignee_id"] is None
    events = [e["event_type"] for e in timeline(client, org["h"], t["id"])]
    assert events[-2:] == ["assigned", "unassigned"]
    assert timeline(client, org["h"], t["id"])[-2]["actor_user_id"] == org["admin"]["user_id"]


def test_assignment_history(client, org, session_factory):
    from app.models.ticket import TicketAssignmentORM
    t = new(client, org["h"])
    for uid in (org["developer"]["user_id"], org["admin"]["user_id"]):
        client.post(f"/tickets/{t['id']}/assign", json={"assignee_id": uid}, headers=org["h"])
    rows = db_rows(session_factory, TicketAssignmentORM, TicketAssignmentORM.ticket_id == t["id"])
    assert len(rows) == 2
    active = [r for r in rows if r.is_active]
    assert len(active) == 1 and active[0].user_id == org["admin"]["user_id"]
    assert all(r.assigned_by_user_id == org["admin"]["user_id"] for r in rows)


@pytest.mark.parametrize("action", ["deactivate", "remove", "demote"])
def test_member_changes_unassign_open_tickets(client, org, action):
    dev_id = org["developer"]["user_id"]
    open_t, done_t = new(client, org["h"]), new(client, org["h"])
    for t in (open_t, done_t):
        client.post(f"/tickets/{t['id']}/assign", json={"assignee_id": dev_id}, headers=org["h"])
    client.post(f"/tickets/{done_t['id']}/resolve", headers=org["h"])

    if action == "deactivate":
        r = client.post(f"/members/{dev_id}/deactivate", headers=org["h"])
    elif action == "remove":
        r = client.delete(f"/members/{dev_id}", headers=org["h"])
    else:
        r = client.patch(f"/members/{dev_id}/role", json={"role": "viewer"}, headers=org["h"])
    assert r.status_code in (200, 204), r.text

    assert client.get(f"/tickets/{open_t['id']}", headers=org["h"]).json()["assignee_id"] is None
    assert client.get(f"/tickets/{done_t['id']}", headers=org["h"]).json()["assignee_id"] == dev_id
    last = timeline(client, org["h"], open_t["id"])[-1]
    assert last["event_type"] == "unassigned" and last["actor_type"] == "system"
    r = client.post(f"/tickets/{open_t['id']}/assign", json={"assignee_id": dev_id}, headers=org["h"])
    assert r.status_code == 422


# ══════════════════════════════════════════════════════════════════════════════
# Stage 4 — messages
# ══════════════════════════════════════════════════════════════════════════════

def test_sender_comes_from_auth_not_body(client, org):
    t = new(client, org["h"])
    r = client.post(f"/tickets/{t['id']}/messages",
                    json={"body": "Hi", "sender_type": "customer"}, headers=org["h"])
    assert r.status_code == 201
    m = r.json()
    assert m["sender_type"] == "agent" and m["sender_user_id"] == org["admin"]["user_id"]
    assert m["sender_customer_id"] is None
    r = client.post(f"/tickets/{t['id']}/messages", json={"body": "Hi", "sender_type": "ai"},
                    headers=H(org["developer"]["access_token"]))
    assert r.json()["sender_type"] == "agent" and r.json()["sender_user_id"] == org["developer"]["user_id"]
    assert client.post(f"/tickets/{t['id']}/messages", json={"body": "x"},
                       headers=H(org["viewer"]["access_token"])).status_code == 403


def test_first_response_and_waiting_side_effects(client, org):
    t = new(client, org["h"])
    client.post(f"/tickets/{t['id']}/messages", json={"body": "note", "is_internal": True}, headers=org["h"])
    got = client.get(f"/tickets/{t['id']}", headers=org["h"]).json()
    assert got["first_response_at"] is None and got["status"] == "open"

    client.post(f"/tickets/{t['id']}/messages", json={"body": "We are on it"}, headers=org["h"])
    got = client.get(f"/tickets/{t['id']}", headers=org["h"]).json()
    assert got["first_response_at"] is not None and got["status"] == "waiting_on_customer"
    last = timeline(client, org["h"], t["id"])[-1]
    assert last["event_type"] == "status_changed" and last["actor_type"] == "system"
    assert last["metadata"]["trigger"] == "agent_reply"


def test_customer_replies_move_status_and_closed_tickets_refuse_messages(client, org):
    key = widget_key(client, org["h"])
    w = widget_ticket(client, key)
    tid, session = w["ticket_id"], {"X-Session-Token": w["session_token"]}

    client.post(f"/tickets/{tid}/messages", json={"body": "Can you send a screenshot?"}, headers=org["h"])
    assert client.get(f"/tickets/{tid}", headers=org["h"]).json()["status"] == "waiting_on_customer"
    assert client.post(f"/widget/tickets/{tid}/messages", json={"body": "Here"}, headers=session).status_code == 201
    assert client.get(f"/tickets/{tid}", headers=org["h"]).json()["status"] == "in_progress"

    client.post(f"/tickets/{tid}/resolve", headers=org["h"])
    client.post(f"/widget/tickets/{tid}/messages", json={"body": "Still broken"}, headers=session)
    got = client.get(f"/tickets/{tid}", headers=org["h"]).json()
    assert got["status"] == "open" and got["resolved_at"] is None
    assert timeline(client, org["h"], tid)[-1]["metadata"]["trigger"] == "customer_reply"

    client.post(f"/tickets/{tid}/close", headers=org["h"])
    r = client.post(f"/widget/tickets/{tid}/messages", json={"body": "hello?"}, headers=session)
    assert r.status_code == 409 and code(r) == "ticket_closed"
    r = client.post(f"/tickets/{tid}/messages", json={"body": "hello"}, headers=org["h"])
    assert r.status_code == 409 and code(r) == "ticket_closed"


def test_widget_never_sees_internal_notes_and_customer_messages_have_customer_id(client, org):
    key = widget_key(client, org["h"])
    w = widget_ticket(client, key)
    tid = w["ticket_id"]
    client.post(f"/tickets/{tid}/messages", json={"body": "secret note", "is_internal": True}, headers=org["h"])
    state = client.get(f"/widget/tickets/{tid}", headers={"X-Session-Token": w["session_token"]}).json()
    assert all(m["body"] != "secret note" for m in state["messages"])
    msgs = client.get(f"/tickets/{tid}/messages", headers=org["h"]).json()
    customer_msgs = [m for m in msgs if m["sender_type"] == "customer"]
    ticket = client.get(f"/tickets/{tid}", headers=org["h"]).json()
    assert customer_msgs and all(m["sender_customer_id"] == ticket["customer_id"] for m in customer_msgs)
    # widget email normalised
    cust = client.get(f"/customers/{ticket['customer_id']}", headers=org["h"]).json()
    assert cust["email"] == "jane@example.com"
    w2 = widget_ticket(client, key, email="  JANE@example.com ")
    assert client.get(f"/tickets/{w2['ticket_id']}", headers=org["h"]).json()["customer_id"] == ticket["customer_id"]


def test_customers_cannot_write_internal_notes(session_factory, client, org):
    from app.schemas.ticket import MessageCreate
    from app.services import ticket_service
    t = new(client, org["h"])

    async def _go():
        async with session_factory() as db:
            await ticket_service.add_message(
                db, t["id"], MessageCreate(body="x", is_internal=True),
                organization_id=org["id"], actor=tp.Actor.customer(None),
            )
    with pytest.raises(tp.TicketRuleError) as exc:
        run(_go())
    assert exc.value.code == "internal_not_allowed"


# ── email ──────────────────────────────────────────────────────────────────────

@pytest.fixture()
def integration(client, org, session_factory):
    async def _create():
        async with session_factory() as db:
            from app.services.email_service import store_integration
            return await store_integration(db, org["id"], "gmail", "support@acme.example.com",
                                           {"access_token": "a", "refresh_token": "r", "expires_in": 36000})
    return run(_create())


def ingest(session_factory, integration, msg_id, thread="thread-1", subject="Login broken", body="I cannot log in"):
    from app.services import email_service

    async def _go():
        async with session_factory() as db:
            integ = await db.get(type(integration), integration.id)
            return await email_service.ingest_inbound_email(
                db, integ, provider="email_gmail", message_id=msg_id, thread_id=thread,
                from_email="cust@example.com", from_name="Cust", subject=subject, body=body,
            )
    return run(_go())


def email_tickets(client, org) -> list[dict]:
    return [t for t in client.get("/tickets", headers=org["h"]).json()["items"] if t["source"] == "email_gmail"]


def test_email_reply_joins_thread_and_closed_thread_opens_new_ticket(client, org, integration, session_factory, monkeypatch):
    send = AsyncMock(return_value=True)
    monkeypatch.setattr("app.services.email_service.send_reply", send)
    assert ingest(session_factory, integration, "m1") is True
    [t] = email_tickets(client, org)
    client.post(f"/tickets/{t['id']}/messages", json={"body": "Try resetting"}, headers=org["h"])
    assert client.get(f"/tickets/{t['id']}", headers=org["h"]).json()["status"] == "waiting_on_customer"

    assert ingest(session_factory, integration, "m2", body="Still broken") is True
    assert len(email_tickets(client, org)) == 1, "reply joined the thread's ticket"
    msgs = client.get(f"/tickets/{t['id']}/messages", headers=org["h"]).json()
    assert msgs[-1]["sender_type"] == "customer" and msgs[-1]["body"] == "Still broken"
    assert client.get(f"/tickets/{t['id']}", headers=org["h"]).json()["status"] == "in_progress"
    assert send.await_count == 1, "inbound customer email is never echoed back"

    client.post(f"/tickets/{t['id']}/close", headers=org["h"])
    assert ingest(session_factory, integration, "m3", body="Again?") is True
    tickets = email_tickets(client, org)
    assert len(tickets) == 2
    newer = next(x for x in tickets if x["id"] != t["id"])
    first = timeline(client, org["h"], newer["id"])[0]
    assert first["metadata"]["previous_ticket_id"] == t["id"]


def test_internal_note_never_emailed_and_delivery_status(client, org, integration, session_factory, monkeypatch):
    send = AsyncMock(return_value=True)
    monkeypatch.setattr("app.services.email_service.send_reply", send)
    ingest(session_factory, integration, "m1")
    [t] = email_tickets(client, org)

    r = client.post(f"/tickets/{t['id']}/messages", json={"body": "internal", "is_internal": True}, headers=org["h"])
    assert r.status_code == 201 and r.json()["delivery_status"] is None
    assert send.await_count == 0

    r = client.post(f"/tickets/{t['id']}/messages", json={"body": "public"}, headers=org["h"])
    assert r.json()["delivery_status"] == "sent"
    assert send.await_count == 1 and send.await_args.args[2] == "public"


def test_email_send_failure_keeps_message(client, org, integration, session_factory, monkeypatch):
    monkeypatch.setattr("app.services.email_service.send_reply", AsyncMock(side_effect=RuntimeError("smtp down")))
    ingest(session_factory, integration, "m1")
    [t] = email_tickets(client, org)
    r = client.post(f"/tickets/{t['id']}/messages", json={"body": "public"}, headers=org["h"])
    assert r.status_code == 201 and r.json()["delivery_status"] == "failed"
    msgs = client.get(f"/tickets/{t['id']}/messages", headers=org["h"]).json()
    assert msgs[-1]["body"] == "public" and msgs[-1]["delivery_status"] == "failed"
    assert timeline(client, org["h"], t["id"])[-1]["event_type"] == "message_delivery_failed"


def test_email_at_ticket_limit_is_recorded_not_retried(client, org, integration, session_factory):
    from app.models.email import EmailMessageORM
    set_ticket_limit(session_factory, org["id"], 0)
    assert ingest(session_factory, integration, "m-limit") is False
    rows = db_rows(session_factory, EmailMessageORM, EmailMessageORM.provider_message_id == "m-limit")
    assert len(rows) == 1 and rows[0].ticket_id is None  # recorded → poller dedup skips it
    assert email_tickets(client, org) == []


# ══════════════════════════════════════════════════════════════════════════════
# Stage 5 — creation
# ══════════════════════════════════════════════════════════════════════════════

def test_input_limits_use_error_envelope(client, org):
    for body in ({"title": "", "message": "m"}, {"title": "   ", "message": "m"},
                 {"title": "x" * 201, "message": "m"}, {"title": "t", "message": "x" * 20001},
                 {"title": "t", "message": "m", "priority": "urgent"}):
        r = client.post("/tickets", json=body, headers=org["h"])
        assert r.status_code == 422, body
        assert code(r) == "validation_error" and r.json()["detail"]["field_errors"]
    t = new(client, org["h"], title="  padded  ")
    assert t["title"] == "padded"
    assert client.get("/tickets", params={"search": "x" * 201}, headers=org["h"]).status_code == 422
    r = client.post(f"/tickets/{t['id']}/messages", json={"body": "x" * 20001}, headers=org["h"])
    assert r.status_code == 422


def test_v1_invalid_enum_is_422_not_500(client, org):
    key = api_key(client, org)
    r = client.post("/v1/tickets", json={"title": "t", "message": "m", "priority": "urgent"}, headers=K(key))
    assert r.status_code == 422 and code(r) == "validation_error"
    r = client.post("/v1/tickets", json={"title": "t", "message": "m", "category": "sales"}, headers=K(key))
    assert r.status_code == 422


def test_customer_link(client, org):
    mine = client.post("/customers", json={"name": "Bob", "email": "bob@x.io"}, headers=org["h"]).json()
    other_org = signup(client, "Other", "owner@other2.example.com")
    theirs = client.post("/customers", json={"name": "Eve", "email": "eve@x.io"},
                         headers=H(other_org["access_token"])).json()
    assert new(client, org["h"], customer_id=mine["id"])["customer_id"] == mine["id"]
    r = client.post("/tickets", json={"title": "t", "message": "m", "customer_id": theirs["id"]}, headers=org["h"])
    assert r.status_code == 422 and code(r) == "invalid_customer"


def test_v1_customer_upsert(client, org):
    key = api_key(client, org)
    a = client.post("/v1/tickets", json={"title": "t", "message": "m", "customer_email": " Carol@Example.COM ",
                                         "customer_name": "Carol"}, headers=K(key))
    b = client.post("/v1/tickets", json={"title": "t2", "message": "m", "customer_email": "carol@example.com"},
                    headers=K(key))
    assert a.status_code == 201 and b.status_code == 201
    assert a.json()["customer_id"] and a.json()["customer_id"] == b.json()["customer_id"]
    cust = client.get(f"/customers/{a.json()['customer_id']}", headers=org["h"]).json()
    assert cust["email"] == "carol@example.com" and cust["name"] == "Carol"
    r = client.post("/v1/tickets", json={"title": "t", "message": "m", "customer_email": "not-an-email"},
                    headers=K(key))
    assert r.status_code == 422 and code(r) == "invalid_customer"


def test_portal_list_defaults_to_production(client, org):
    key = api_key(client, org, env="test", name="t")
    test_t = client.post("/v1/tickets", json={"title": "t", "message": "m"}, headers=K(key)).json()
    prod_t = new(client, org["h"])
    ids = [t["id"] for t in client.get("/tickets", headers=org["h"]).json()["items"]]
    assert prod_t["id"] in ids and test_t["id"] not in ids
    ids = [t["id"] for t in client.get("/tickets?environment=test", headers=org["h"]).json()["items"]]
    assert ids == [test_t["id"]]


def test_ticket_limit_on_every_path_and_test_env_not_counted(client, org, session_factory):
    set_ticket_limit(session_factory, org["id"], 2)
    test_key = api_key(client, org, env="test", name="t")
    live_key = api_key(client, org, name="live")
    for _ in range(3):  # test tickets: never refused, never counted
        assert client.post("/v1/tickets", json={"title": "t", "message": "m"}, headers=K(test_key)).status_code == 201
    assert tickets_created(session_factory, org["id"]) == 0

    new(client, org["h"])
    assert tickets_created(session_factory, org["id"]) == 1, "portal path persists the increment"
    assert client.post("/v1/tickets", json={"title": "t", "message": "m"}, headers=K(live_key)).status_code == 201
    assert tickets_created(session_factory, org["id"]) == 2

    r = client.post("/tickets", json={"title": "t", "message": "m"}, headers=org["h"])
    assert r.status_code == 402 and code(r) == "ticket_limit_exceeded"
    assert r.json()["detail"]["limit"] == 2 and r.json()["detail"]["current"] == 2
    r = client.post("/v1/tickets", json={"title": "t", "message": "m"}, headers=K(live_key))
    assert r.status_code == 402 and code(r) == "ticket_limit_exceeded"
    # Doc 19: customer channels (widget, email) may go 10 % (at least 1) over the limit, so the
    # widget gets one more ticket; past that the visitor sees a neutral 503, never "upgrade".
    wkey = widget_key(client, org["h"])
    r = client.post("/widget/tickets", json={"name": "J", "email": "j@x.io", "message": "m"},
                    headers={"X-Widget-Key": wkey})
    assert r.status_code == 201
    r = client.post("/widget/tickets", json={"name": "J", "email": "j@x.io", "message": "again"},
                    headers={"X-Widget-Key": wkey})
    assert r.status_code == 503 and code(r) == "support_unavailable"
    assert tickets_created(session_factory, org["id"]) == 3


def test_widget_and_v1_paths_count_tickets(client, org, session_factory):
    widget_ticket(client, widget_key(client, org["h"]))
    assert tickets_created(session_factory, org["id"]) == 1
    client.post("/v1/tickets", json={"title": "t", "message": "m"}, headers=K(api_key(client, org)))
    assert tickets_created(session_factory, org["id"]) == 2


def test_idempotency_portal(client, org, session_factory):
    h = {**org["h"], "Idempotency-Key": "abc-123"}
    a = client.post("/tickets", json={"title": "t", "message": "m"}, headers=h)
    b = client.post("/tickets", json={"title": "t", "message": "m"}, headers=h)
    assert a.status_code == 201 and b.status_code == 200
    assert b.headers.get("Idempotent-Replay") == "true" and a.json()["id"] == b.json()["id"]
    assert tickets_created(session_factory, org["id"]) == 1
    c = client.post("/tickets", json={"title": "t", "message": "different"}, headers=h)
    assert c.status_code == 409 and code(c) == "idempotency_key_reused"
    assert client.post("/tickets", json={"title": "t", "message": "m"},
                       headers={**org["h"], "Idempotency-Key": "x" * 256}).status_code == 422


def test_idempotency_v1_and_expiry(client, org, session_factory):
    from app.models.ticket import TicketIdempotencyKeyORM
    live, test = api_key(client, org, name="l"), api_key(client, org, env="test", name="t")
    body = {"title": "t", "message": "m"}
    a = client.post("/v1/tickets", json=body, headers={**K(live), "Idempotency-Key": "k1"})
    b = client.post("/v1/tickets", json=body, headers={**K(live), "Idempotency-Key": "k1"})
    c = client.post("/v1/tickets", json=body, headers={**K(test), "Idempotency-Key": "k1"})
    assert (a.status_code, b.status_code, c.status_code) == (201, 200, 201)
    assert a.json()["id"] == b.json()["id"] != c.json()["id"], "keys are scoped per environment"

    [row] = db_rows(session_factory, TicketIdempotencyKeyORM, TicketIdempotencyKeyORM.environment == "production")
    db_update(session_factory, TicketIdempotencyKeyORM, row.id, created_at=utc_now() - timedelta(hours=25))
    d = client.post("/v1/tickets", json=body, headers={**K(live), "Idempotency-Key": "k1"})
    assert d.status_code == 201 and d.json()["id"] != a.json()["id"], "expired keys are reusable"

    # the maintenance purge drops keys older than 24 h (the fresh one for ``d`` stays)
    from app.services import ticket_service
    [fresh] = db_rows(session_factory, TicketIdempotencyKeyORM, TicketIdempotencyKeyORM.ticket_id == d.json()["id"])
    db_update(session_factory, TicketIdempotencyKeyORM, fresh.id, created_at=utc_now() - timedelta(hours=25))

    async def _purge():
        async with session_factory() as db:
            return await ticket_service.purge_idempotency_keys(db)
    assert run(_purge()) == 1


def test_ticket_id_format_and_collision_retry(client, org, monkeypatch):
    first = new(client, org["h"])
    assert first["id"].startswith("TKT-") and len(first["id"]) == 14
    ids = iter([first["id"], "TKT-NEWID00001"])
    monkeypatch.setattr("app.core.ticket_policy.new_ticket_id", lambda: next(ids))
    assert new(client, org["h"])["id"] == "TKT-NEWID00001"
    monkeypatch.setattr("app.core.ticket_policy.new_ticket_id", lambda: first["id"])
    r = client.post("/tickets", json={"title": "t", "message": "m"}, headers=org["h"])
    assert r.status_code == 503 and code(r) == "ticket_id_unavailable"


# ══════════════════════════════════════════════════════════════════════════════
# Stage 6 — actors, no-op events, webhooks after commit
# ══════════════════════════════════════════════════════════════════════════════

def test_events_record_the_real_actor(client, org):
    t = new(client, org["h"])
    created = timeline(client, org["h"], t["id"])[0]
    assert created["actor_type"] == "agent" and created["actor_user_id"] == org["admin"]["user_id"]

    key = api_key(client, org)
    v1 = client.post("/v1/tickets", json={"title": "t", "message": "m"}, headers=K(key)).json()
    ev = timeline(client, org["h"], v1["id"])[0]
    assert ev["actor_type"] == "api_key" and ev["actor_user_id"] is None and ev["metadata"]["api_key_id"]

    w = widget_ticket(client, widget_key(client, org["h"]))
    ev = timeline(client, org["h"], w["ticket_id"])[0]
    assert ev["actor_type"] == "customer" and ev["metadata"]["customer_id"]

    dev_h = H(org["developer"]["access_token"])
    client.patch(f"/tickets/{t['id']}", json={"priority": "high"}, headers=dev_h)
    last = timeline(client, org["h"], t["id"])[-1]
    assert last["event_type"] == "priority_changed" and last["actor_user_id"] == org["developer"]["user_id"]
    n = len(timeline(client, org["h"], t["id"]))
    client.patch(f"/tickets/{t['id']}", json={"priority": "high", "category": "general"}, headers=dev_h)
    assert len(timeline(client, org["h"], t["id"])) == n, "no events for unchanged values"


def test_webhooks_staged_in_transaction_and_dispatched_after_commit(client, org, session_factory, webhooks):
    from app.models.webhook import WebhookDeliveryORM
    r = client.post("/webhooks/endpoints", json={
        "url": "https://hooks.example.com/x", "events": ["ticket.created", "ticket.updated", "ticket.resolved"],
    }, headers=org["h"])
    assert r.status_code == 201
    t = new(client, org["h"])
    assert len(webhooks) == 1 and len(webhooks[0]) == 1
    [row] = db_rows(session_factory, WebhookDeliveryORM, WebhookDeliveryORM.id == webhooks[0][0])
    assert row.event_type == "ticket.created" and row.payload["ticket_id"] == t["id"]

    client.post(f"/tickets/{t['id']}/close", headers=org["h"])
    row = db_rows(session_factory, WebhookDeliveryORM, WebhookDeliveryORM.id == webhooks[-1][0])[0]
    assert row.event_type == "ticket.updated" and row.payload["change"] == "closed"
    client.post(f"/tickets/{t['id']}/reopen", headers=org["h"])
    client.post(f"/tickets/{t['id']}/assign", json={"assignee_id": org["developer"]["user_id"]}, headers=org["h"])
    changes = [db_rows(session_factory, WebhookDeliveryORM, WebhookDeliveryORM.id == ids[0])[0].payload.get("change")
               for ids in webhooks[-2:]]
    assert changes == ["reopened", "assigned"]

    # a refused change stages nothing
    n = len(db_rows(session_factory, WebhookDeliveryORM))
    client.patch(f"/tickets/{t['id']}", json={"status": "open"}, headers=org["h"])  # no-op
    client.post(f"/tickets/{t['id']}/assign", json={"assignee_id": "USR-NOPE"}, headers=org["h"])
    assert len(db_rows(session_factory, WebhookDeliveryORM)) == n


def test_failed_transaction_leaves_no_ticket_and_no_delivery(client, org, session_factory, webhooks, monkeypatch):
    from app.models.ticket import TicketORM
    from app.models.webhook import WebhookDeliveryORM
    from app.services.ticket_service import core
    client.post("/webhooks/endpoints", json={"url": "https://hooks.example.com/x", "events": ["ticket.created"]},
                headers=org["h"])

    def _boom(self, data):
        raise RuntimeError("fail before commit")
    monkeypatch.setattr(core.Effects, "broadcast", _boom)
    r = client.post("/tickets", json={"title": "t", "message": "m"}, headers=org["h"])
    assert r.status_code == 500
    assert db_rows(session_factory, TicketORM) == []
    assert db_rows(session_factory, WebhookDeliveryORM) == []
    assert webhooks == []


def test_dispatch_happens_after_commit(client, org, session_factory, monkeypatch):
    """The dispatcher sees committed rows from an independent session."""
    from app.models.webhook import WebhookDeliveryORM
    seen: list[int] = []

    async def _dispatch(db, ids):
        async with session_factory() as other:
            seen.append(len((await other.execute(
                select(WebhookDeliveryORM).where(WebhookDeliveryORM.id.in_(ids)))).scalars().all()))

    monkeypatch.setattr("app.services.webhook_service.dispatch_deliveries", _dispatch)
    client.post("/webhooks/endpoints", json={"url": "https://hooks.example.com/x", "events": ["ticket.created"]},
                headers=org["h"])
    new(client, org["h"])
    assert seen == [1]


# ══════════════════════════════════════════════════════════════════════════════
# Stage 7 — SLA and escalation
# ══════════════════════════════════════════════════════════════════════════════

def _hours(t) -> float:
    from datetime import datetime
    return (datetime.fromisoformat(t["sla_due_at"]) - datetime.fromisoformat(t["created_at"])).total_seconds() / 3600


def test_sla_by_priority_and_recomputed_on_change(client, org):
    for prio, hours in tp.SLA_HOURS.items():
        t = new(client, org["h"], priority=prio)
        assert round(_hours(t)) == hours, prio
        assert t["sla_breached"] is False and t["sla_remaining_seconds"] > 0
    t = new(client, org["h"], priority="low")
    t = client.patch(f"/tickets/{t['id']}", json={"priority": "critical"}, headers=org["h"]).json()
    assert round(_hours(t)) == 4


def test_sla_breached_and_done_tickets(client, org, session_factory):
    from app.models.ticket import TicketORM
    t = new(client, org["h"])
    db_update(session_factory, TicketORM, t["id"], sla_due_at=utc_now() - timedelta(hours=1))
    got = client.get(f"/tickets/{t['id']}", headers=org["h"]).json()
    assert got["sla_breached"] is True and got["sla_remaining_seconds"] < 0
    got = client.post(f"/tickets/{t['id']}/resolve", headers=org["h"]).json()
    assert got["sla_breached"] is False and got["sla_remaining_seconds"] is None


def test_escalation_rules(client, org):
    t = new(client, org["h"], priority="low")
    r = client.post(f"/tickets/{t['id']}/escalate", headers=org["h"]).json()
    assert r["priority"] == "medium" and r["status"] == "in_progress" and round(_hours(r)) == 72
    ev = timeline(client, org["h"], t["id"])[-1]
    assert ev["event_type"] == "ticket_escalated" and (ev["old_value"], ev["new_value"]) == ("low", "medium")
    assert ev["metadata"] == {"status_from": "open", "status_to": "in_progress"}

    for _ in range(3):
        r = client.post(f"/tickets/{t['id']}/escalate", headers=org["h"]).json()
    assert r["priority"] == "critical"
    n = len(timeline(client, org["h"], t["id"]))
    client.post(f"/tickets/{t['id']}/escalate", headers=org["h"])
    assert len(timeline(client, org["h"], t["id"])) == n, "critical + in progress: nothing to escalate"

    client.post(f"/tickets/{t['id']}/resolve", headers=org["h"])
    r = client.post(f"/tickets/{t['id']}/escalate", headers=org["h"])
    assert r.status_code == 409 and code(r) == "invalid_status_transition"


# ══════════════════════════════════════════════════════════════════════════════
# Isolation
# ══════════════════════════════════════════════════════════════════════════════

def test_every_ticket_endpoint_hides_other_organizations(client, org):
    t = new(client, org["h"])
    other = H(signup(client, "Rival", "owner@rival.example.com")["access_token"])
    tid = t["id"]
    calls = [
        ("get", f"/tickets/{tid}", None), ("patch", f"/tickets/{tid}", {"priority": "high"}),
        ("get", f"/tickets/{tid}/messages", None), ("post", f"/tickets/{tid}/messages", {"body": "x"}),
        ("get", f"/tickets/{tid}/timeline", None), ("post", f"/tickets/{tid}/assign", {"assignee_id": None}),
        ("post", f"/tickets/{tid}/resolve", None), ("post", f"/tickets/{tid}/close", None),
        ("post", f"/tickets/{tid}/reopen", None), ("post", f"/tickets/{tid}/escalate", None),
    ]
    for method, url, body in calls:
        r = getattr(client, method)(url, json=body, headers=other) if body is not None else getattr(client, method)(url, headers=other)
        assert r.status_code == 404, (method, url, r.status_code)
    got = client.get(f"/tickets/{tid}", headers=org["h"]).json()
    assert got["status"] == "open" and got["priority"] == "medium"
