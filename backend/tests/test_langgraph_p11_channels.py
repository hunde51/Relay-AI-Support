"""Phase P11 — channel triggers, AI webhook events and ``/v1`` messages
(docs/recovery/33-langgraph-p11-channels.md, docs/recovery/langgraph-all.md §26 P11; D12).

The requests go through the real HTTP API; the model, the knowledge search and the broker are fakes.
"""
import json

import pytest
from sqlalchemy import select

from app.core import webhook_policy as wp
from app.core.ai_policy import stored_policy
from app.core.config import settings
from app.models.ai import AIRunORM, AISuggestedActionORM
from app.models.org import OrganizationSettingsORM
from app.models.ticket import TicketEventORM
from app.models.webhook import WebhookDeliveryORM
from app.schemas.ticket import MessageCreate
from app.services import ai_command_service as commands
from app.services import ai_run_service, email_service, ticket_service
from app.services.rag_service import SearchOutcome
from test_langgraph_p10_auto import NOTE, auto  # noqa: F401
from test_langgraph_p7_finalize import REPLY_TEXT, Retrieval, get, new_ticket, org, process, q, start, v2  # noqa: F401

AI_EVENTS = ["ai.proposal.created", "ai.proposal.executed"]


def channels(client, org, *names):  # noqa: F811
    r = client.patch("/settings/ai", json={"auto_trigger_channels": list(names)}, headers=org["h"])
    assert r.status_code == 200 and r.json()["auto_trigger_channels"] == list(names), r.text


def api_key(client, org, env="production", scopes=("tickets:read", "tickets:write")) -> dict:  # noqa: F811
    r = client.post("/api-keys", json={"name": env, "environment": env, "scopes": list(scopes)}, headers=org["h"])
    assert r.status_code == 201, r.text
    return {"X-API-Key": r.json()["key"]}


def v1_ticket(client, key, expected=201, **headers) -> str:
    r = client.post("/v1/tickets", json={"title": "Export", "message": "How do I export my data?"},
                    headers={**key, **headers})
    assert r.status_code == expected, r.text
    return r.json()["id"]


def runs(session_factory, tid):
    return get(session_factory, AIRunORM, AIRunORM.ticket_id == tid)


def skips(session_factory, tid):
    return get(session_factory, TicketEventORM, TicketEventORM.ticket_id == tid,
               TicketEventORM.event_type == "ai_skipped")


@pytest.fixture()
def mailbox(client, org, session_factory):  # noqa: F811
    async def _create(db):
        return (await email_service.store_integration(
            db, org["organization_id"], "gmail", "support@acme.example.com",
            {"access_token": "a", "refresh_token": "r", "expires_in": 36000})).id
    return q(session_factory, _create)


def mail(session_factory, mailbox, message_id, thread="T1"):
    from app.models.email import EmailIntegrationORM, EmailMessageORM

    async def _go(db):
        integration = await db.get(EmailIntegrationORM, mailbox)
        created = await email_service.ingest_inbound_email(
            db, integration, provider="email_gmail", message_id=message_id, thread_id=thread,
            from_email="cust@example.com", from_name="Cust", subject="Export", body="How do I export?")
        tid = (await db.execute(select(EmailMessageORM.ticket_id).where(
            EmailMessageORM.provider_message_id == message_id))).scalar_one()
        return created, tid
    return q(session_factory, _go)


# ── Which channels start AI (D12) ────────────────────────────────────────────────────────────

def test_only_the_widget_starts_ai_by_default(client, session_factory, org, v2, mailbox):  # noqa: F811
    assert client.get("/settings/ai", headers=org["h"]).json()["auto_trigger_channels"] == ["widget"]
    api = v1_ticket(client, api_key(client, org))
    created, email = mail(session_factory, mailbox, "m1")
    assert created is True
    for tid in (api, email):
        assert runs(session_factory, tid) == [] and skips(session_factory, tid) == []    # and no noise
    assert v2["sent"] == []


@pytest.mark.parametrize("allowed,started", [(["widget"], True), (["api", "email"], False), ([], False)])
def test_the_widget_can_be_turned_off(client, session_factory, org, v2, allowed, started):  # noqa: F811
    channels(client, org, *allowed)
    tid = new_ticket(client, org)
    out = q(session_factory, lambda db: ai_run_service.enqueue(db, tid, trigger="widget_message"))
    assert bool(out.get("run_id")) is started and (started or out["reason"] == "channel_off")
    # A person can always start it.
    assert q(session_factory, lambda db: ai_run_service.enqueue(db, tid, trigger="manual"))["run_id"]


@pytest.mark.parametrize("on", [True, False])
def test_the_widget_endpoint_follows_the_setting(client, session_factory, org, v2, on):  # noqa: F811
    channels(client, org, *(["widget"] if on else []))
    key = client.post("/settings/widget", json={"name": "Site"}, headers=org["h"]).json()["key"]
    r = client.post("/widget/tickets", json={"name": "V", "email": "v@example.com", "message": "Need help"},
                    headers={"X-Widget-Key": key})
    assert r.status_code == 201 and r.json()["session_token"], r.text
    assert [x.trigger for x in runs(session_factory, r.json()["ticket_id"])] == (["widget_ticket"] if on else [])


def test_api_ticket_starts_one_run_when_turned_on(client, session_factory, org, v2):  # noqa: F811
    channels(client, org, "widget", "api")
    key = api_key(client, org)
    tid = v1_ticket(client, key, **{"Idempotency-Key": "abc"})
    [run] = runs(session_factory, tid)
    assert (run.trigger, run.status, run.requested_by_user_id) == ("api_ticket", "queued", None)
    assert v2["sent"] == [run.id]
    process(session_factory, run.id)
    assert v1_ticket(client, key, 200, **{"Idempotency-Key": "abc"}) == tid                # a replay
    assert len(runs(session_factory, tid)) == 1


def test_email_starts_ai_for_the_ticket_and_for_each_reply(client, session_factory, org, v2, mailbox):  # noqa: F811
    channels(client, org, "email")
    _, tid = mail(session_factory, mailbox, "m1")
    [first] = runs(session_factory, tid)
    assert first.trigger == "email"
    process(session_factory, first.id)
    assert mail(session_factory, mailbox, "m2") == (True, tid)
    assert [r.trigger for r in runs(session_factory, tid)] == ["email", "email"]


@pytest.mark.parametrize("held", ["quota", "suspended"])
def test_a_held_email_starts_ai_when_released(client, session_factory, org, v2, mailbox, held):  # noqa: F811
    from app.models.email import EmailMessageORM

    channels(client, org, "email")

    async def _hold(db):
        row = EmailMessageORM(
            email_integration_id=mailbox, provider_message_id="held", provider_thread_id="T9",
            from_address="cust@example.com", to_address="support@acme.example.com", subject="Export",
            body_text="How do I export?", direction="inbound", quota_blocked=held == "quota",
            inbound_status="org_suspended" if held == "suspended" else None)
        db.add(row)
        await db.commit()
        release = (email_service.release_quota_blocked_emails if held == "quota"
                   else email_service.release_suspended_emails)
        assert (await release(db))["released"] == 1
        await db.refresh(row)
        return row.ticket_id
    [run] = runs(session_factory, q(session_factory, _hold))
    assert run.trigger == "email"


def test_ai_trouble_never_fails_the_ticket(client, session_factory, org, v2, mailbox, monkeypatch):  # noqa: F811
    channels(client, org, "api", "email")

    async def boom(*a, **kw):
        raise RuntimeError("database trouble")
    monkeypatch.setattr(ai_run_service, "enqueue", boom)
    assert v1_ticket(client, api_key(client, org))
    assert mail(session_factory, mailbox, "m1")[0] is True


def test_an_api_ticket_over_the_ai_limit_is_still_created(client, session_factory, org, v2):  # noqa: F811
    channels(client, org, "api")
    assert client.patch("/settings/plan", json={"monthly_ai_run_limit": 1}, headers=org["h"]).status_code == 200
    key = api_key(client, org)
    v1_ticket(client, key)
    tid = v1_ticket(client, key)
    assert runs(session_factory, tid) == [] and len(skips(session_factory, tid)) == 1


def test_automatic_runs_on_test_tickets_are_capped_per_day(client, session_factory, org, v2, monkeypatch):  # noqa: F811
    """Test tickets use no monthly quota, so without this a test key could spend without limit."""
    monkeypatch.setattr(settings, "AI_MAX_TEST_AUTO_RUNS_PER_ORG_PER_DAY", 2)
    channels(client, org, "api")
    test, live = api_key(client, org, "test"), api_key(client, org)
    made = [v1_ticket(client, test) for _ in range(3)]
    assert [len(runs(session_factory, t)) for t in made] == [1, 1, 0]
    assert len(skips(session_factory, made[2])) == 1
    assert len(runs(session_factory, v1_ticket(client, live))) == 1                        # production unaffected


@pytest.mark.parametrize("stored,expected", [
    (None, ["widget", "api"]), ({}, ["widget", "api"]), ({"ai_policy": "broken"}, ["widget", "api"]),
    ({"ai_policy": {"auto_trigger_channels": ["sms"]}}, ["widget", "api"]),
    ({"ai_policy": {"auto_trigger_channels": "api"}}, ["widget", "api"]),
    ({"ai_policy": {"auto_trigger_channels": ["api"], "proposal_ttl_hours": -1}}, ["api"]),
    ({"ai_policy": {"auto_trigger_channels": []}}, []),
])
def test_invalid_stored_channels_fall_back_to_the_default(stored, expected):
    assert stored_policy(stored).auto_trigger_channels == expected


def test_organizations_do_not_share_the_setting(client, session_factory, org, v2):  # noqa: F811
    """``org`` turned API tickets off; a new company has them on by default (2026-12-25)."""
    r = client.post("/organizations", json={"org_name": "Other Co", "admin_email": "o@other.example.com",
                                            "admin_name": "O", "password": "Password123!"})
    other = {"h": {"Authorization": f"Bearer {r.json()['access_token']}"}}
    assert len(runs(session_factory, v1_ticket(client, api_key(client, other)))) == 1
    assert runs(session_factory, v1_ticket(client, api_key(client, org))) == []


# ── Webhook events ───────────────────────────────────────────────────────────────────────────

def endpoint(client, org, environment="all", events=AI_EVENTS) -> str:  # noqa: F811
    r = client.post("/webhooks/endpoints", headers=org["h"], json={
        "url": "https://hooks.example.com/ai", "events": events, "environment": environment})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def sent(session_factory, endpoint_id) -> list[dict]:
    return [d.payload for d in get(session_factory, WebhookDeliveryORM, WebhookDeliveryORM.endpoint_id == endpoint_id)]


def proposal(session_factory, tid) -> AISuggestedActionORM:
    return get(session_factory, AISuggestedActionORM, AISuggestedActionORM.ticket_id == tid)[-1]


async def _fresh(*_):
    return None


@pytest.fixture()
def fresh(monkeypatch):
    """The fake knowledge document is not in the database, so freshness is not what is tested here."""
    monkeypatch.setattr(commands, "staleness", _fresh)


def test_created_and_executed_are_sent_once_with_ids_and_types_only(client, session_factory, org, v2, fresh, webhook_sandbox):  # noqa: F811
    ep = endpoint(client, org)
    tid = new_ticket(client, org)
    run_id = start(session_factory, tid)
    process(session_factory, run_id)
    process(session_factory, run_id)                                                       # delivered twice
    p = proposal(session_factory, tid)
    [created] = sent(session_factory, ep)
    assert created["type"] == "ai.proposal.created" and created["ticket_id"] == tid
    assert created["data"]["proposal"] == {
        "id": p.id, "ticket_id": tid, "ai_run_id": run_id, "type": "customer_reply", "status": "pending",
        "requires_approval": True, "revision": 1, "parent_id": None, "decision_mode": None, "message_id": None,
        "executed_at": None}

    r = client.post(f"/ai/actions/{p.id}/approve", json={"execute": True}, headers=org["h"])
    assert r.status_code == 200, r.text
    assert client.post(f"/ai/actions/{p.id}/execute", headers=org["h"]).status_code == 409
    [_, executed] = sent(session_factory, ep)
    data = executed["data"]["proposal"]
    assert executed["type"] == "ai.proposal.executed" and data["id"] == p.id
    assert (data["status"], data["decision_mode"]) == ("executed", "human") and data["executed_at"].endswith("Z")
    assert len(webhook_sandbox.queued) == 2                                                # both handed to the sender

    # The id leads to the reply through /v1; the payloads hold no text and no personal data.
    page = client.get(f"/v1/tickets/{tid}/messages", headers=api_key(client, org)).json()
    assert [(m["id"], m["sender_type"], m["body"]) for m in page["items"]] == [(data["message_id"], "ai", REPLY_TEXT)]
    text = json.dumps([created, executed])
    assert "Settings →" not in text and "export" not in text.lower() and "@" not in text


def test_a_person_editing_a_proposal_announces_the_new_one(client, session_factory, org, v2, fresh):  # noqa: F811
    ep = endpoint(client, org)
    tid = new_ticket(client, org)
    process(session_factory, start(session_factory, tid))
    original = proposal(session_factory, tid)
    q(session_factory, lambda db: _edit(db, original, org["user_id"]))
    events = [(e["type"], e["data"]["proposal"]) for e in sent(session_factory, ep)]
    assert [t for t, _ in events] == ["ai.proposal.created", "ai.proposal.created", "ai.proposal.executed"]
    revision = events[1][1]
    assert revision["parent_id"] == original.id and revision["status"] == "approved" and revision["revision"] == 2
    assert events[2][1]["id"] == revision["id"]


async def _edit(db, p, user_id):
    out = await commands.edit(db, p.id, organization_id=p.organization_id, user_id=user_id,
                              body="Open Settings, then Data, then Export [1].")
    await commands.execute(db, out.proposal.id, organization_id=p.organization_id, user_id=user_id)


def test_an_automatic_internal_note_is_announced_without_a_message_id(client, session_factory, org, auto):  # noqa: F811
    ep = endpoint(client, org)
    tid = new_ticket(client, org)
    process(session_factory, start(session_factory, tid))
    [pid] = auto["auto_sent"]
    assert q(session_factory, lambda db: commands.execute_auto(db, pid))["status"] == "executed"
    q(session_factory, lambda db: commands.execute_auto(db, pid))                          # delivered twice
    [created, executed] = [e["data"]["proposal"] for e in sent(session_factory, ep)]
    assert created["requires_approval"] is False and created["type"] == "internal_note"
    assert executed["decision_mode"] == "auto" and executed["message_id"] is None
    assert NOTE.summary not in json.dumps(sent(session_factory, ep))


def test_a_stale_proposal_is_not_announced(client, session_factory, org, v2, monkeypatch):  # noqa: F811
    from app.services import ai_workflow_runner

    ep = endpoint(client, org)
    real = ai_workflow_runner._is_stale

    async def stale(*a):
        return True, (await real(*a))[1]
    monkeypatch.setattr(ai_workflow_runner, "_is_stale", stale)
    tid = new_ticket(client, org)
    process(session_factory, start(session_factory, tid))
    assert proposal(session_factory, tid).approval_status == "stale" and sent(session_factory, ep) == []


def test_nothing_is_sent_when_the_execution_is_rolled_back(client, session_factory, org, v2, fresh, monkeypatch):  # noqa: F811
    ep = endpoint(client, org, events=["ai.proposal.executed"])
    tid = new_ticket(client, org)
    process(session_factory, start(session_factory, tid))
    p, user = proposal(session_factory, tid), org["user_id"]
    from app.services import webhook_service

    real = webhook_service.stage_proposal_event

    async def staged_then_boom(*a):
        await real(*a)
        raise RuntimeError("fail before commit")
    monkeypatch.setattr(webhook_service, "stage_proposal_event", staged_then_boom)
    with pytest.raises(RuntimeError):
        q(session_factory, lambda db: commands.approve(db, p.id, organization_id=p.organization_id, user_id=user,
                                                       execute=True))
    assert sent(session_factory, ep) == [] and proposal(session_factory, tid).approval_status != "executed"


def test_test_tickets_never_reach_a_production_endpoint(client, session_factory, org, v2):  # noqa: F811
    channels(client, org, "api")
    live, test = endpoint(client, org, "production"), endpoint(client, org, "test")
    tid = v1_ticket(client, api_key(client, org, "test"))
    process(session_factory, runs(session_factory, tid)[0].id)
    assert sent(session_factory, live) == []
    assert [e["environment"] for e in sent(session_factory, test)] == ["test"]


def test_a_proposal_of_the_old_workflow_always_says_it_needs_a_person(client, session_factory, org):  # noqa: F811
    """Proposals stored before P13 may say ``requires_approval = False``, but never ran on their own."""
    from ai_fakes import seed_proposal

    ep = endpoint(client, org)
    tid = new_ticket(client, org)
    pid = seed_proposal(session_factory, org["organization_id"], tid, requires_approval=False)
    for step in ("approve", "execute"):
        assert client.post(f"/ai/actions/{pid}/{step}", headers=org["h"]).status_code == 200
    [event] = sent(session_factory, ep)
    assert event["data"]["proposal"]["id"] == pid and event["data"]["proposal"]["requires_approval"] is True


def test_ai_events_are_in_the_catalog(client, org):  # noqa: F811
    assert wp.EVENT_CATALOG[-2:] == tuple(AI_EVENTS)
    assert set(AI_EVENTS) <= set(client.get("/webhooks/events", headers=org["h"]).json()["events"])


# ── GET /v1/tickets/{id}/messages ────────────────────────────────────────────────────────────

def say(session_factory, org, tid, body, internal=False):  # noqa: F811
    from app.core.ticket_policy import Actor

    async def _go(db):
        await ticket_service.add_message(db, tid, MessageCreate(body=body, is_internal=internal),
                                         organization_id=org["organization_id"], actor=Actor.system())
    q(session_factory, _go)


def test_messages_are_paged_and_never_include_internal_notes(client, session_factory, org, v2):  # noqa: F811
    key = api_key(client, org)
    tid = v1_ticket(client, key)
    for i in range(3):
        say(session_factory, org, tid, f"public {i}")
        say(session_factory, org, tid, f"secret {i}", internal=True)
    first = client.get(f"/v1/tickets/{tid}/messages?page_size=2", headers=key)
    second = client.get(f"/v1/tickets/{tid}/messages?page_size=2&page=2", headers=key).json()
    body = first.json()
    assert (body["total"], body["pages"], body["page"], body["page_size"]) == (3, 2, 1, 2)
    assert [m["body"] for m in body["items"] + second["items"]] == ["public 0", "public 1", "public 2"]
    assert set(body["items"][0]) == {"id", "ticket_id", "sender_type", "body", "created_at"}
    assert "secret" not in first.text and first.headers.get("X-RateLimit-Limit")
    for bad in ("page=0", "page_size=0", "page_size=101"):
        assert client.get(f"/v1/tickets/{tid}/messages?{bad}", headers=key).status_code == 422


def test_messages_respect_scope_environment_and_organization(client, session_factory, org, v2):  # noqa: F811
    live, test = api_key(client, org), api_key(client, org, "test")
    tid, test_tid = v1_ticket(client, live), v1_ticket(client, test)
    r = client.post("/organizations", json={"org_name": "Other Co", "admin_email": "o@other.example.com",
                                            "admin_name": "O", "password": "Password123!"})
    stranger = api_key(client, {"h": {"Authorization": f"Bearer {r.json()['access_token']}"}})
    for key, ticket_id, status in [(live, tid, 200), (test, test_tid, 200), (test, tid, 404), (live, test_tid, 404),
                                   (stranger, tid, 404), (live, "TKT-none", 404),
                                   (api_key(client, org, scopes=("tickets:write",)), tid, 403), ({}, tid, 401)]:
        assert client.get(f"/v1/tickets/{ticket_id}/messages", headers=key).status_code == status
