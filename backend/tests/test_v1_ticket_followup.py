"""``POST /v1/tickets/{id}/messages``: the customer's follow-up, sent by the organization's backend
(docs/recovery/33-langgraph-p11-channels.md §4, closed by this endpoint)."""
import os

import pytest

from app.core import ticket_policy as tp
from app.models.ticket import TicketORM
from test_langgraph_p11_channels import api_key, channels, runs, v1_ticket
from test_langgraph_p7_finalize import get, org, process, v2  # noqa: F401


def follow_up(client, key, tid, body="Still broken after the reset.", expected=201):
    r = client.post(f"/v1/tickets/{tid}/messages", json={"body": body}, headers=key)
    assert r.status_code == expected, r.text
    return r


def status_of(session_factory, tid):
    [t] = get(session_factory, TicketORM, TicketORM.id == tid)
    return t.status


def test_follow_up_joins_the_conversation_as_the_customer(client, session_factory, org, v2):  # noqa: F811
    key = api_key(client, org)
    tid = v1_ticket(client, key)
    r = follow_up(client, key, tid)
    msg = r.json()
    assert set(msg) == {"id", "ticket_id", "sender_type", "body", "created_at"}
    assert (msg["ticket_id"], msg["sender_type"], msg["body"]) == (tid, "customer", "Still broken after the reset.")
    assert r.headers.get("X-RateLimit-Limit") and r.headers.get("X-RateLimit-Remaining")
    page = client.get(f"/v1/tickets/{tid}/messages", headers=key).json()
    assert [(m["id"], m["sender_type"]) for m in page["items"]] == [(msg["id"], "customer")]


def test_follow_up_reopens_and_resumes_like_other_channels(client, session_factory, org, v2):  # noqa: F811
    key = api_key(client, org)
    tid = v1_ticket(client, key)
    assert client.post(f"/tickets/{tid}/messages", json={"body": "Try a reset."}, headers=org["h"]).status_code in (200, 201)
    assert status_of(session_factory, tid) == tp.WAITING
    follow_up(client, key, tid)
    assert status_of(session_factory, tid) == tp.IN_PROGRESS
    r = client.patch(f"/tickets/{tid}", json={"status": "resolved"}, headers=org["h"])
    assert r.status_code == 200, r.text
    follow_up(client, key, tid)
    assert status_of(session_factory, tid) == tp.OPEN


def test_a_closed_ticket_refuses_follow_ups(client, session_factory, org, v2):  # noqa: F811
    key = api_key(client, org)
    tid = v1_ticket(client, key)
    for status in ("resolved", "closed"):
        assert client.patch(f"/tickets/{tid}", json={"status": status}, headers=org["h"]).status_code == 200
    r = follow_up(client, key, tid, expected=409)
    assert r.json()["detail"]["code"] == "ticket_closed"


def test_follow_up_validation(client, session_factory, org, v2):  # noqa: F811
    key = api_key(client, org)
    tid = v1_ticket(client, key)
    for payload in ({}, {"body": ""}, {"body": "   "}, {"body": "x" * (tp.BODY_MAX + 1)}):
        r = client.post(f"/v1/tickets/{tid}/messages", json=payload, headers=key)
        assert r.status_code == 422, (payload, r.text)
        assert r.json()["detail"]["code"] == "validation_error" and "body" in r.json()["detail"]["field_errors"]


def test_follow_up_respects_scope_environment_and_organization(client, session_factory, org, v2):  # noqa: F811
    live, test = api_key(client, org), api_key(client, org, "test")
    tid, test_tid = v1_ticket(client, live), v1_ticket(client, test)
    r = client.post("/organizations", json={"org_name": "Other Co", "admin_email": "o@other.example.com",
                                            "admin_name": "O", "password": "Password123!"})
    stranger = api_key(client, {"h": {"Authorization": f"Bearer {r.json()['access_token']}"}})
    read_only = api_key(client, org, scopes=("tickets:read",))
    for key, ticket_id, status in [(test, tid, 404), (live, test_tid, 404), (stranger, tid, 404),
                                   (live, "TKT-none", 404), (read_only, tid, 403), ({}, tid, 401),
                                   ({"X-API-Key": "relayai_live_wrong"}, tid, 401),
                                   (test, test_tid, 201), (live, tid, 201)]:
        assert client.post(f"/v1/tickets/{ticket_id}/messages", json={"body": "hi"}, headers=key).status_code == status
    # Nothing was written by the refused calls.
    assert client.get(f"/v1/tickets/{tid}/messages", headers=live).json()["total"] == 1


def test_follow_up_starts_ai_only_when_the_api_channel_is_on(client, session_factory, org, v2):  # noqa: F811
    key = api_key(client, org)
    off = v1_ticket(client, key)
    follow_up(client, key, off)
    assert runs(session_factory, off) == []
    channels(client, org, "widget", "api")
    tid = v1_ticket(client, key)
    [first] = runs(session_factory, tid)
    process(session_factory, first.id)
    follow_up(client, key, tid)
    assert [r.trigger for r in runs(session_factory, tid)] == ["api_ticket", "api_message"]


def test_ai_trouble_never_fails_the_follow_up(client, session_factory, org, v2, monkeypatch):  # noqa: F811
    from app.services import ai_run_service

    channels(client, org, "api")
    key = api_key(client, org)
    tid = v1_ticket(client, key)

    async def boom(*a, **kw):
        raise RuntimeError("database trouble")
    monkeypatch.setattr(ai_run_service, "enqueue", boom)
    follow_up(client, key, tid)


# ── Idempotency-Key on follow-ups ────────────────────────────────────────────────────────────

def test_a_retried_follow_up_is_added_once(client, session_factory, org, v2):  # noqa: F811
    key = api_key(client, org)
    tid = v1_ticket(client, key)
    headers = {**key, "Idempotency-Key": "retry-1"}
    first = client.post(f"/v1/tickets/{tid}/messages", json={"body": "Hello?"}, headers=headers)
    again = client.post(f"/v1/tickets/{tid}/messages", json={"body": "Hello?"}, headers=headers)
    assert first.status_code == 201 and "Idempotent-Replay" not in first.headers
    assert again.status_code == 200 and again.headers["Idempotent-Replay"] == "true"
    assert again.json() == first.json()
    assert client.get(f"/v1/tickets/{tid}/messages", headers=key).json()["total"] == 1
    # Without a key, or with a new one, each request adds a message.
    follow_up(client, key, tid, "Hello?")
    follow_up(client, {**key, "Idempotency-Key": "retry-2"}, tid, "Hello?")
    assert client.get(f"/v1/tickets/{tid}/messages", headers=key).json()["total"] == 3


def test_reusing_a_key_for_other_content_is_refused(client, session_factory, org, v2):  # noqa: F811
    key = api_key(client, org)
    tid, other = v1_ticket(client, key), v1_ticket(client, key)
    headers = {**key, "Idempotency-Key": "k"}
    follow_up(client, headers, tid, "first")
    for ticket_id, body in ((tid, "different text"), (other, "first")):
        r = client.post(f"/v1/tickets/{ticket_id}/messages", json={"body": body}, headers=headers)
        assert r.status_code == 409 and r.json()["detail"]["code"] == "idempotency_key_reused", r.text
    assert client.get(f"/v1/tickets/{other}/messages", headers=key).json()["total"] == 0


def test_keys_are_scoped_to_environment_and_organization(client, session_factory, org, v2):  # noqa: F811
    live, test = api_key(client, org), api_key(client, org, "test")
    lt, tt = v1_ticket(client, live), v1_ticket(client, test)
    follow_up(client, {**live, "Idempotency-Key": "same"}, lt, "hi")
    follow_up(client, {**test, "Idempotency-Key": "same"}, tt, "hi")      # 201: another environment


def test_invalid_idempotency_keys_are_rejected(client, session_factory, org, v2):  # noqa: F811
    key = api_key(client, org)
    tid = v1_ticket(client, key)
    for bad in ("x" * 256, "tab\there"):
        r = client.post(f"/v1/tickets/{tid}/messages", json={"body": "hi"}, headers={**key, "Idempotency-Key": bad})
        assert r.status_code == 422 and r.json()["detail"]["code"] == "invalid_idempotency_key", r.text
    assert client.get(f"/v1/tickets/{tid}/messages", headers=key).json()["total"] == 0


def test_a_replay_starts_no_second_ai_run(client, session_factory, org, v2):  # noqa: F811
    channels(client, org, "api")
    key = api_key(client, org)
    tid = v1_ticket(client, key)
    [first] = runs(session_factory, tid)
    process(session_factory, first.id)
    headers = {**key, "Idempotency-Key": "once"}
    follow_up(client, headers, tid, "More details")
    [run] = [r for r in runs(session_factory, tid) if r.trigger == "api_message"]
    process(session_factory, run.id)
    assert client.post(f"/v1/tickets/{tid}/messages", json={"body": "More details"}, headers=headers).status_code == 200
    assert [r.trigger for r in runs(session_factory, tid)].count("api_message") == 1


def test_expired_keys_are_purged_and_can_be_used_again(client, session_factory, org, v2):  # noqa: F811
    from datetime import timedelta

    from sqlalchemy import update

    from app.models.base import utc_now
    from app.models.ticket import TicketMessageIdempotencyKeyORM as Row
    from app.services import ticket_service
    from test_langgraph_p7_finalize import q

    key = api_key(client, org)
    tid = v1_ticket(client, key)
    headers = {**key, "Idempotency-Key": "old"}
    follow_up(client, headers, tid, "hi")

    async def age(db):
        await db.execute(update(Row).values(created_at=utc_now() - timedelta(hours=25)))
        await db.commit()
    q(session_factory, age)
    follow_up(client, headers, tid, "hi")            # expired: a new message, not a replay
    q(session_factory, age)
    assert q(session_factory, ticket_service.purge_message_idempotency_keys) == 1
    assert get(session_factory, Row) == []


@pytest.mark.skipif(not os.environ.get("RELAYAI_TEST_PG_URL"), reason="RELAYAI_TEST_PG_URL not set")
def test_concurrent_retries_add_one_message_on_postgres():
    """Eight simultaneous retries of one follow-up (same Idempotency-Key): exactly one message."""
    import asyncio

    from sqlalchemy import func, select

    from app.models.ticket import TicketMessageORM
    from test_auth_postgres_concurrency import _with_temp_database

    async def body(client, factory):
        r = await client.post("/organizations", json={"org_name": "Race Co", "admin_email": "owner@race.example.com",
                                                       "admin_name": "Owner", "password": "CorrectHorse-42!"})
        h = {"Authorization": f"Bearer {r.json()['access_token']}"}
        k = (await client.post("/api-keys", json={"name": "race", "environment": "production",
                                                   "scopes": ["tickets:read", "tickets:write"]}, headers=h)).json()["key"]
        key = {"X-API-Key": k}
        tid = (await client.post("/v1/tickets", json={"title": "Race", "message": "Help"}, headers=key)).json()["id"]
        results = await asyncio.gather(*[
            client.post(f"/v1/tickets/{tid}/messages", json={"body": "Once only"},
                        headers={**key, "Idempotency-Key": "race-1"}) for _ in range(8)])
        assert sorted(r.status_code for r in results) == [200] * 7 + [201], [r.text for r in results]
        assert len({r.json()["id"] for r in results}) == 1
        async with factory() as db:
            count = (await db.execute(select(func.count()).select_from(TicketMessageORM).where(
                TicketMessageORM.ticket_id == tid))).scalar_one()
        assert count == 1

    asyncio.run(_with_temp_database(body))
