"""Phase P8 — the command layer and the approval lifecycle (docs/recovery/30-langgraph-p8-commands.md,
docs/recovery/langgraph-all.md §18, §19; D8, D10, D18).

Proposals are seeded the way ``finalize_run`` saves them (``ai_fakes.seed_proposal``) and decided
over the API. Real concurrency needs PostgreSQL: see ``test_concurrent_executes_apply_once_on_postgres``
(opt-in through ``RELAYAI_TEST_PG_URL``, like the doc-14 race tests).
"""
import asyncio
import os
from datetime import timedelta

import pytest
from sqlalchemy import func, select, update

from ai_fakes import seed_document, seed_proposal, seed_proposal_async
from app.core.config import settings
from app.models.ai import AIRunORM, AISuggestedActionORM
from app.models.audit import AuditLogORM
from app.models.base import utc_now
from app.models.ticket import TicketMessageORM, TicketORM

PW = "Password123!"


def run(coro):
    return asyncio.run(coro)


def with_session(session_factory, fn):
    async def _r():
        async with session_factory() as db:
            return await fn(db)
    return run(_r())


def H(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def signup(client, name: str, email: str) -> dict:
    r = client.post("/organizations", json={"org_name": name, "admin_email": email,
                                            "admin_name": "Owner", "password": PW})
    assert r.status_code == 201, r.text
    body = r.json()
    body["h"] = H(body["access_token"])
    return body


@pytest.fixture()
def org(client):
    return signup(client, "Commands Co", "owner@commands.example.com")


@pytest.fixture()
def outbox(monkeypatch):
    sent: list[dict] = []
    monkeypatch.setattr("app.api.invitations.send_invitation_email", lambda **kw: sent.append(kw) or True)
    return sent


@pytest.fixture()
def staged(monkeypatch):
    """Webhook events staged in the command's transaction, by event type."""
    from app.services import webhook_service

    events: list[str] = []

    async def stage(db, organization_id, event_type, payload):
        events.append(event_type)
        return []

    monkeypatch.setattr(webhook_service, "stage_deliveries", stage)
    return events


def new_ticket(client, org, title="Export help") -> str:
    r = client.post("/tickets", json={"title": title, "message": "How do I export my data?"}, headers=org["h"])
    assert r.status_code == 201, r.text
    return r.json()["id"]


def proposal(session_factory, org, tid, **kw) -> str:
    return seed_proposal(session_factory, org["organization_id"], tid, **kw)


def get(session_factory, model, id_):
    return with_session(session_factory, lambda db: db.get(model, id_))


def set_row(session_factory, model, id_, **values):
    async def _u(db):
        await db.execute(update(model).where(model.id == id_).values(**values))
        await db.commit()
    with_session(session_factory, _u)


def messages(session_factory, tid) -> list[TicketMessageORM]:
    async def _q(db):
        return (await db.execute(select(TicketMessageORM).where(TicketMessageORM.ticket_id == tid)
                                 .order_by(TicketMessageORM.created_at))).scalars().all()
    return with_session(session_factory, _q)


def audits(session_factory, resource_id) -> list[str]:
    async def _q(db):
        return (await db.execute(select(AuditLogORM.action).where(AuditLogORM.resource_id == resource_id)
                                 .order_by(AuditLogORM.created_at))).scalars().all()
    return with_session(session_factory, _q)


def approve(client, org, pid, execute=False, key=None):
    headers = {**org["h"], **({"Idempotency-Key": key} if key else {})}
    return client.post(f"/ai/actions/{pid}/approve", json={"execute": execute}, headers=headers)


def execute(client, org, pid, key=None):
    headers = {**org["h"], **({"Idempotency-Key": key} if key else {})}
    return client.post(f"/ai/actions/{pid}/execute", headers=headers)


def code(resp) -> str:
    return resp.json()["detail"]["code"]


# ── Execution by proposal type ───────────────────────────────────────────────────────────────

def test_approve_and_execute_a_reply_in_one_step(client, session_factory, org, staged):
    tid = new_ticket(client, org)
    pid = proposal(session_factory, org, tid, body="Open Settings → Data → Export.")

    r = approve(client, org, pid, execute=True)
    assert r.status_code == 200, r.text
    assert r.json()["approval_status"] == "executed" and r.json()["result"]["is_internal"] is False

    p = get(session_factory, AISuggestedActionORM, pid)
    assert (p.approval_status, p.decision_mode, p.executed_by_user_id) == ("executed", "human", org["user_id"])
    assert p.approved_by_user_id == org["user_id"] and p.executed_at is not None
    reply = [m for m in messages(session_factory, tid) if m.body == "Open Settings → Data → Export."]
    assert len(reply) == 1 and reply[0].sender_type == "ai" and reply[0].is_internal is False
    assert audits(session_factory, pid) == ["approve", "execute"]
    assert "ticket.resolved" not in staged and len(staged) == len(set(staged))   # each event staged once


def test_reply_and_resolve_commit_together(client, session_factory, org, staged):
    tid = new_ticket(client, org)
    pid = proposal(session_factory, org, tid, payload={"then_status": "resolved"})

    r = approve(client, org, pid, execute=True)
    assert r.status_code == 200 and r.json()["result"]["status"] == "resolved"
    assert get(session_factory, TicketORM, tid).status == "resolved"
    assert staged.count("ticket.resolved") == 1


def test_a_failing_resolve_keeps_neither_the_reply_nor_the_status(client, session_factory, org, monkeypatch):
    """D8: the reply and the status change are one transaction."""
    from app.core.ticket_policy import TicketRuleError
    from app.services.ticket_service import core

    async def refuse(*a, **kw):
        raise TicketRuleError("invalid_transition", 409, message="no")

    monkeypatch.setattr(core, "apply_status", refuse)
    tid = new_ticket(client, org)
    pid = proposal(session_factory, org, tid, body="Unique reply text 7f3", payload={"then_status": "resolved"})

    r = approve(client, org, pid, execute=True)
    assert r.status_code == 409 and code(r) == "proposal_failed" and r.json()["detail"]["reason"] == "invalid_transition"
    assert not any(m.body == "Unique reply text 7f3" for m in messages(session_factory, tid))
    assert get(session_factory, TicketORM, tid).status == "open"
    p = get(session_factory, AISuggestedActionORM, pid)
    assert (p.approval_status, p.error_code) == ("failed", "invalid_transition")
    assert audits(session_factory, pid)[-1] == "execute_failed"


def test_an_unexpected_error_rolls_back_and_leaves_the_proposal_retryable(client, session_factory, org, monkeypatch):
    from app.services import ai_command_service

    async def boom(*a, **kw):
        raise RuntimeError("database went away")

    tid = new_ticket(client, org)
    pid = proposal(session_factory, org, tid)
    assert approve(client, org, pid).status_code == 200
    monkeypatch.setattr(ai_command_service, "_apply", boom)
    r = execute(client, org, pid)
    assert r.status_code == 500 and "database went away" not in r.text
    assert get(session_factory, AISuggestedActionORM, pid).approval_status == "approved"
    assert audits(session_factory, pid) == ["approve", "execute_failed"]
    monkeypatch.undo()
    assert execute(client, org, pid).status_code == 200


def test_clarifying_question_internal_note_and_escalation(client, session_factory, org):
    tid = new_ticket(client, org)
    ask = proposal(session_factory, org, tid, kind="clarifying_question", body="Which workspace do you mean?")
    assert approve(client, org, ask, execute=True).status_code == 200
    note = proposal(session_factory, org, tid, kind="internal_note", body="Customer is on the legacy plan.")
    assert approve(client, org, note, execute=True).status_code == 200
    esc = proposal(session_factory, org, tid, kind="escalation", body="Needs billing.",
                   payload={"escalation_team": "billing"})
    r = approve(client, org, esc, execute=True)
    assert r.status_code == 200 and r.json()["result"]["escalated"] is True

    by_body = {m.body: m for m in messages(session_factory, tid)}
    assert by_body["Which workspace do you mean?"].is_internal is False
    assert by_body["Customer is on the legacy plan."].is_internal is True
    assert by_body["Needs billing.\n\nSuggested team: billing"].is_internal is True
    assert get(session_factory, TicketORM, tid).priority == "high"


def test_reply_on_an_email_ticket_is_emailed_once_after_commit(client, session_factory, org, monkeypatch):
    from app.services import email_service

    sent: list[str] = []

    async def send_reply(db, ticket_id, body):
        msg = (await db.execute(select(func.count()).select_from(TicketMessageORM).where(
            TicketMessageORM.ticket_id == ticket_id, TicketMessageORM.body == body))).scalar_one()
        sent.append((ticket_id, body, msg))
        return True

    monkeypatch.setattr(email_service, "send_reply", send_reply)
    tid = new_ticket(client, org)
    set_row(session_factory, TicketORM, tid, source="email_gmail")
    pid = proposal(session_factory, org, tid, body="Emailed answer")

    assert approve(client, org, pid, execute=True).status_code == 200
    assert execute(client, org, pid).status_code == 409
    assert sent == [(tid, "Emailed answer", 1)]          # once, and the message was already committed
    assert [m.delivery_status for m in messages(session_factory, tid) if m.body == "Emailed answer"] == ["sent"]


def test_legacy_tool_proposals_cannot_be_executed(client, session_factory, org):
    tid = new_ticket(client, org)
    pid = proposal(session_factory, org, tid, proposal_type=None, action_type="resolve_ticket", status="approved")
    r = execute(client, org, pid)
    assert r.status_code == 409 and code(r) == "unsupported_proposal"
    assert get(session_factory, TicketORM, tid).status == "open"


# ── Exactly once ─────────────────────────────────────────────────────────────────────────────

def test_execute_is_idempotent_with_the_same_key(client, session_factory, org):
    tid = new_ticket(client, org)
    pid = proposal(session_factory, org, tid, body="Only once")
    assert approve(client, org, pid).status_code == 200

    first = execute(client, org, pid, key="click-1")
    again = execute(client, org, pid, key="click-1")
    other = execute(client, org, pid, key="click-2")
    assert first.status_code == 200 and again.status_code == 200 and again.json()["idempotent_replay"] is True
    assert again.json()["message_id"] == first.json()["message_id"]
    assert other.status_code == 409 and code(other) == "proposal_already_executed"
    assert [m.body for m in messages(session_factory, tid)].count("Only once") == 1


def test_decisions_on_decided_proposals_conflict(client, session_factory, org):
    tid = new_ticket(client, org)
    pid = proposal(session_factory, org, tid)
    r = execute(client, org, pid)
    assert r.status_code == 409 and code(r) == "proposal_not_approved"
    assert client.post(f"/ai/actions/{pid}/reject", json={"reason_code": "tone", "comment": "too curt"},
                       headers=org["h"]).status_code == 200
    for resp in (approve(client, org, pid), execute(client, org, pid),
                 client.post(f"/ai/actions/{pid}/edit", json={"body": "x"}, headers=org["h"]),
                 client.post(f"/ai/actions/{pid}/reject", json={}, headers=org["h"])):
        assert resp.status_code == 409, resp.text
    p = get(session_factory, AISuggestedActionORM, pid)
    assert p.execution_result == {"rejection": {"reason_code": "tone", "comment": "too curt"}}
    assert p.rejected_by_user_id == org["user_id"]


def test_unknown_rejection_reason_is_refused(client, session_factory, org):
    tid = new_ticket(client, org)
    pid = proposal(session_factory, org, tid)
    r = client.post(f"/ai/actions/{pid}/reject", json={"reason_code": "meh"}, headers=org["h"])
    assert r.status_code == 422 and code(r) == "invalid_reject_reason"
    assert get(session_factory, AISuggestedActionORM, pid).approval_status == "pending"


@pytest.mark.skipif(not os.environ.get("RELAYAI_TEST_PG_URL"), reason="RELAYAI_TEST_PG_URL not set")
def test_concurrent_executes_apply_once_on_postgres():
    """Eight simultaneous executes (and approve+execute calls) on one proposal: one wins."""
    from test_auth_postgres_concurrency import _with_temp_database

    async def body(client, factory):
        r = await client.post("/organizations", json={"org_name": "Race Co", "admin_email": "owner@race.example.com",
                                                       "admin_name": "Owner", "password": PW})
        org = r.json()
        h = H(org["access_token"])
        tid = (await client.post("/tickets", json={"title": "Race", "message": "Help"}, headers=h)).json()["id"]

        for mode in ("execute", "approve_execute"):
            text = f"Race reply {mode}"
            pid = await seed_proposal_async(factory, org["organization_id"], tid, body=text)
            if mode == "execute":
                assert (await client.post(f"/ai/actions/{pid}/approve", json={}, headers=h)).status_code == 200
                calls = [client.post(f"/ai/actions/{pid}/execute", headers=h) for _ in range(8)]
            else:
                calls = [client.post(f"/ai/actions/{pid}/approve", json={"execute": True}, headers=h)
                         for _ in range(8)]
            results = await asyncio.gather(*calls)
            assert sorted(r.status_code for r in results) == [200] + [409] * 7, [r.text for r in results]
            async with factory() as db:
                count = (await db.execute(select(func.count()).select_from(TicketMessageORM).where(
                    TicketMessageORM.ticket_id == tid, TicketMessageORM.body == text))).scalar_one()
                assert count == 1
                assert (await db.get(AISuggestedActionORM, pid)).approval_status == "executed"

    run(_with_temp_database(body))


# ── Freshness (§18.5) ────────────────────────────────────────────────────────────────────────

def refused(client, session_factory, org, pid, *, status, reason):
    r = approve(client, org, pid, execute=True)
    assert r.status_code == 409, r.text
    assert r.json()["detail"]["reason"] == reason and r.json()["detail"]["status"] == status
    p = get(session_factory, AISuggestedActionORM, pid)
    assert (p.approval_status, p.error_code) == (status, reason)     # the refusal is kept
    assert audits(session_factory, pid) == ["approve_refused"]
    return r


def test_expired_proposal(client, session_factory, org):
    tid = new_ticket(client, org)
    pid = proposal(session_factory, org, tid, expires_at=utc_now() - timedelta(minutes=1))
    assert code(refused(client, session_factory, org, pid, status="expired", reason="expired")) == "proposal_expired"


def test_closed_ticket_cancels(client, session_factory, org):
    tid = new_ticket(client, org)
    pid = proposal(session_factory, org, tid)
    set_row(session_factory, TicketORM, tid, status="closed")
    assert code(refused(client, session_factory, org, pid, status="canceled", reason="ticket_closed")) == \
        "proposal_canceled"


def test_ai_disabled_cancels(client, session_factory, org):
    tid = new_ticket(client, org)
    pid = proposal(session_factory, org, tid)
    assert client.patch("/settings/ai", json={"ai_enabled": False}, headers=org["h"]).status_code == 200
    refused(client, session_factory, org, pid, status="canceled", reason="ai_disabled")


def test_inactive_organization_cancels(client, session_factory, org):
    """Checked by the service itself (the portal no longer accepts the org's logins)."""
    from app.models.org import OrganizationORM
    from app.services import ai_command_service as commands

    tid = new_ticket(client, org)
    pid = proposal(session_factory, org, tid)
    set_row(session_factory, OrganizationORM, org["organization_id"], status="suspended")
    with pytest.raises(commands.CommandRefused) as exc:
        with_session(session_factory, lambda db: commands.approve(
            db, pid, organization_id=org["organization_id"], user_id=org["user_id"], execute=True))
    assert exc.value.code == "proposal_canceled"
    assert get(session_factory, AISuggestedActionORM, pid).error_code == "org_inactive"


def test_reply_to_a_resolved_ticket_is_stale(client, session_factory, org):
    tid = new_ticket(client, org)
    pid = proposal(session_factory, org, tid)
    set_row(session_factory, TicketORM, tid, status="resolved")
    assert code(refused(client, session_factory, org, pid, status="stale", reason="ticket_resolved")) == \
        "proposal_stale"


def test_new_message_makes_the_proposal_stale(client, session_factory, org):
    tid = new_ticket(client, org)
    pid = proposal(session_factory, org, tid)
    r = client.post(f"/tickets/{tid}/messages", json={"body": "An agent answered meanwhile."}, headers=org["h"])
    assert r.status_code in (200, 201), r.text
    refused(client, session_factory, org, pid, status="stale", reason="conversation_changed")


def test_an_internal_note_does_not_make_the_proposal_stale(client, session_factory, org):
    tid = new_ticket(client, org)
    pid = proposal(session_factory, org, tid)
    r = client.post(f"/tickets/{tid}/messages", json={"body": "note", "is_internal": True}, headers=org["h"])
    assert r.status_code in (200, 201), r.text
    assert approve(client, org, pid, execute=True).status_code == 200


@pytest.mark.parametrize("change", ["deleted", "new_version", "missing"])
def test_changed_evidence_makes_the_proposal_stale(client, session_factory, org, change):
    from app.models.knowledge import KnowledgeDocumentORM

    tid = new_ticket(client, org)
    doc = f"DOC-{change}"
    if change != "missing":
        seed_document(session_factory, org["organization_id"], doc, f"VER-{change}")
    pid = proposal(session_factory, org, tid,
                   payload={"references": [{"index": 1, "document_id": doc, "version_id": f"VER-{change}"}]})
    if change == "deleted":
        set_row(session_factory, KnowledgeDocumentORM, doc, status="deleted", deleted_at=utc_now())
    elif change == "new_version":
        set_row(session_factory, KnowledgeDocumentORM, doc, active_version_id=None)
    refused(client, session_factory, org, pid, status="stale", reason="evidence_changed")


# ── Edit (§19.4, D10) ────────────────────────────────────────────────────────────────────────

def test_edit_creates_an_approved_revision_sent_as_the_editor(client, session_factory, org, staged):
    tid = new_ticket(client, org)
    pid = proposal(session_factory, org, tid, body="Draft answer")

    r = client.post(f"/ai/actions/{pid}/edit", json={"body": "Open Settings, then Data, then Export."},
                    headers=org["h"])
    assert r.status_code == 200, r.text
    rev = r.json()
    assert (rev["parent_id"], rev["revision"], rev["approval_status"]) == (pid, 2, "approved")
    original = get(session_factory, AISuggestedActionORM, pid)
    assert (original.approval_status, original.superseded_by_id) == ("superseded", rev["id"])

    out = execute(client, org, rev["id"])
    assert out.status_code == 200, out.text
    sent = [m for m in messages(session_factory, tid) if m.body == "Open Settings, then Data, then Export."]
    assert len(sent) == 1 and sent[0].sender_type == "agent" and sent[0].sender_user_id == org["user_id"]
    assert audits(session_factory, rev["id"]) == ["edit", "execute"]
    assert not any(m.body == "Draft answer" for m in messages(session_factory, tid))


@pytest.mark.parametrize("body,issue", [
    ("   ", "block:empty_body"),
    ("See [9] for details.", "block:citation_out_of_range"),
])
def test_edit_with_blocking_problems_is_refused(client, session_factory, org, body, issue):
    tid = new_ticket(client, org)
    pid = proposal(session_factory, org, tid)
    r = client.post(f"/ai/actions/{pid}/edit", json={"body": body}, headers=org["h"])
    assert r.status_code == 422 and code(r) == "edit_rejected"
    assert issue in r.json()["detail"]["issues"], r.json()
    assert get(session_factory, AISuggestedActionORM, pid).approval_status == "pending"


# ── Who may decide ───────────────────────────────────────────────────────────────────────────

def test_developers_and_other_organizations_cannot_decide(client, session_factory, org, outbox):
    tid = new_ticket(client, org)
    pid = proposal(session_factory, org, tid)
    r = client.post("/invitations", json={"email": "dev@commands.example.com", "role": "developer"}, headers=org["h"])
    assert r.status_code == 201
    r = client.post("/invitations/accept", json={"token": outbox[-1]["plain_token"], "name": "Dev", "password": PW})
    dev = H(r.json()["access_token"])
    other = signup(client, "Other Co", "owner@other.example.com")

    assert client.post(f"/ai/actions/{pid}/approve", json={}, headers=dev).status_code == 403
    r = client.post(f"/ai/actions/{pid}/approve", json={}, headers=other["h"])
    assert r.status_code == 404 and code(r) == "proposal_not_found"
    assert get(session_factory, AISuggestedActionORM, pid).approval_status == "pending"


def test_the_service_rechecks_the_person(client, session_factory, org):
    """F-08: the role is re-read when deciding, not trusted from the route."""
    from app.models.org import UserORM
    from app.services import ai_command_service as commands

    tid = new_ticket(client, org)
    pid = proposal(session_factory, org, tid)
    set_row(session_factory, UserORM, org["user_id"], role="developer")
    with pytest.raises(commands.CommandRefused) as exc:
        with_session(session_factory, lambda db: commands.approve(
            db, pid, organization_id=org["organization_id"], user_id=org["user_id"]))
    assert (exc.value.code, exc.value.status_code) == ("not_authorized", 403)


# ── Runs, tools, maintenance, metrics ────────────────────────────────────────────────────────

def test_cancel_a_queued_run_releases_its_reservation(client, session_factory, org, monkeypatch):
    from app.services import ai_run_service

    monkeypatch.setattr(settings, "REDIS_URL", "redis://test-broker:6379/0")
    monkeypatch.setattr(ai_run_service, "dispatch", lambda run_id, *, countdown=None: True)
    released: list[str] = []
    real_release = ai_run_service._release

    async def spy(db, run_id):
        released.append(run_id)
        await real_release(db, run_id)

    monkeypatch.setattr(ai_run_service, "_release", spy)
    tid = new_ticket(client, org)
    r = client.post(f"/ai/tickets/{tid}/run", headers=org["h"])
    assert r.status_code in (200, 202), r.text
    run_id = r.json()["run_id"]

    r = client.post(f"/ai/runs/{run_id}/cancel", headers=org["h"])
    assert r.status_code == 200 and r.json()["status"] == "canceled", r.text
    assert released == [run_id] and get(session_factory, AIRunORM, run_id).canceled_at is not None
    again = client.post(f"/ai/runs/{run_id}/cancel", headers=org["h"])
    assert again.status_code == 409 and code(again) == "ai_run_not_active"
    other = signup(client, "Other Co", "owner@other-runs.example.com")
    assert client.post(f"/ai/runs/{run_id}/cancel", headers=other["h"]).status_code == 404


def test_the_v1_graph_cannot_change_a_ticket_through_tools(client, session_factory, org):
    """C1: an LLM-requested write tool is refused; reads still work."""
    from app.ai_engine.tool_integration import handle_llm_tool_requests

    tid = new_ticket(client, org)

    async def _go(db):
        run_ = AIRunORM(organization_id=org["organization_id"], ticket_id=tid, status="running")
        db.add(run_)
        await db.commit()
        state = {"db": db, "ai_run_id": run_.id, "ticket_id": tid}
        write = await handle_llm_tool_requests(state, '{"tool": {"name": "create_internal_note", '
                                                      '"arguments": {"ticket_id": "%s", "body": "hi"}}}' % tid)
        read = await handle_llm_tool_requests(state, '{"tool": {"name": "get_ticket", '
                                                     '"arguments": {"ticket_id": "%s"}}}' % tid)
        return write, read

    write, read = with_session(session_factory, _go)
    assert write == {"create_internal_note": {"error": "tool_not_available"}}
    assert read["get_ticket"]["ticket"]["id"] == tid
    assert not any(m.body == "hi" for m in messages(session_factory, tid))


def test_maintenance_expires_and_cancels_proposals(client, session_factory, org):
    from app.services import ai_run_service

    t1, t2, t3 = new_ticket(client, org, "a"), new_ticket(client, org, "b"), new_ticket(client, org, "c")
    old = proposal(session_factory, org, t1, expires_at=utc_now() - timedelta(hours=1))
    closed = proposal(session_factory, org, t2, status="approved")
    fresh = proposal(session_factory, org, t3)
    done = proposal(session_factory, org, t1, status="rejected", expires_at=utc_now() - timedelta(hours=1))
    set_row(session_factory, TicketORM, t2, status="closed")

    out = with_session(session_factory, ai_run_service.run_maintenance)
    assert (out["proposals_expired"], out["proposals_ticket_closed"]) == (1, 1)
    status = {pid: get(session_factory, AISuggestedActionORM, pid).approval_status for pid in (old, closed, fresh, done)}
    assert status == {old: "expired", closed: "canceled", fresh: "pending", done: "rejected"}


def test_auto_resolution_counts_only_automatically_executed_proposals(client, session_factory, org):
    tid = new_ticket(client, org)
    pid = proposal(session_factory, org, tid)
    assert approve(client, org, pid, execute=True).status_code == 200          # human: not counted
    proposal(session_factory, org, tid, status="executed", decision_mode="auto",
             execution_result={"status": "resolved"})
    proposal(session_factory, org, tid, kind="internal_note", status="executed", decision_mode="auto",
             execution_result={"status": "open"})                              # P10: not a resolution
    with_session(session_factory, lambda db: _run_with_resolve(db, org["organization_id"], tid))

    assert client.get("/analytics/auto-resolution-rate", headers=org["h"]).json()["auto_resolved"] == 1
    assert client.get("/dashboard/ai-performance", headers=org["h"]).json()["auto_resolved"] == 1


async def _run_with_resolve(db, organization_id, tid):
    db.add(AIRunORM(organization_id=organization_id, ticket_id=tid, status="completed", final_decision="resolve"))
    await db.commit()


def test_a_v1_graph_proposal_is_executable(client, session_factory, org, monkeypatch):
    """With the default ``AI_WORKFLOW_VERSION=v1`` the v1 graph still makes the proposals; they
    carry a ``proposal_type`` so the command service can act on them (its "resolve" replies and
    resolves)."""
    from test_langgraph_p1_safety import FakeLLM, process, seed_run
    from app.services import rag_service

    async def no_knowledge(*a, **kw):
        return []

    monkeypatch.setattr(rag_service, "search_knowledge", no_knowledge)
    tid = new_ticket(client, org)
    run_id = seed_run(session_factory, org["organization_id"], tid)
    assert process(session_factory, run_id, FakeLLM())["status"] == "completed"
    action = with_session(session_factory, lambda db: db.scalar(
        select(AISuggestedActionORM).where(AISuggestedActionORM.ai_run_id == run_id)))
    assert (action.action_type, action.proposal_type) == ("resolve", "customer_reply")

    r = approve(client, org, action.id, execute=True)
    assert r.status_code == 200, r.text
    assert r.json()["result"]["status"] == "resolved"
    assert any(m.body == "Here is how to do it." and m.sender_type == "ai" for m in messages(session_factory, tid))


def test_old_tool_api_proposals_use_their_argument_text(client, session_factory, org):
    tid = new_ticket(client, org)
    pid = proposal(session_factory, org, tid, action_type="send_customer_reply",
                   payload={"response": None, "arguments": {"body": "From the old tool API"}})
    assert approve(client, org, pid, execute=True).status_code == 200
    assert any(m.body == "From the old tool API" for m in messages(session_factory, tid))


def test_v1_resolve_and_escalate_without_text_still_apply(client, session_factory, org):
    t1, t2, t3 = (new_ticket(client, org, n) for n in "abc")
    resolve = proposal(session_factory, org, t1, body="", action_type="resolve")
    escalate = proposal(session_factory, org, t2, body="", kind="escalation")
    reply = proposal(session_factory, org, t3, body="")
    before = len(messages(session_factory, t1))
    assert approve(client, org, resolve, execute=True).json()["result"]["status"] == "resolved"
    assert approve(client, org, escalate, execute=True).json()["result"]["escalated"] is True
    assert len(messages(session_factory, t1)) == before
    r = approve(client, org, reply, execute=True)
    assert r.status_code == 409 and r.json()["detail"]["reason"] == "empty_proposal"


def test_approve_and_execute_replays_with_the_same_key(client, session_factory, org):
    """A retry after a lost response gets the stored result; nothing is sent twice."""
    tid = new_ticket(client, org)
    pid = proposal(session_factory, org, tid, body="One click")
    first = approve(client, org, pid, execute=True, key="k1")
    again = approve(client, org, pid, execute=True, key="k1")
    assert first.status_code == again.status_code == 200 and again.json()["result"]["idempotent_replay"] is True
    assert approve(client, org, pid, execute=True, key="k2").status_code == 409
    assert [m.body for m in messages(session_factory, tid)].count("One click") == 1


def test_the_role_check_ignores_a_user_already_loaded_in_the_session(client, session_factory, org):
    from app.models.org import UserORM
    from app.services import ai_command_service as commands

    tid = new_ticket(client, org)
    pid = proposal(session_factory, org, tid)

    async def _go(db):
        user = await db.get(UserORM, org["user_id"])                     # as the login check does
        await db.execute(update(UserORM).where(UserORM.id == user.id).values(role="developer")
                         .execution_options(synchronize_session=False))
        await db.commit()
        assert user.role != "developer"                                  # the session copy is old
        await commands.approve(db, pid, organization_id=org["organization_id"], user_id=user.id)

    with pytest.raises(commands.CommandRefused) as exc:
        with_session(session_factory, _go)
    assert exc.value.code == "not_authorized"
