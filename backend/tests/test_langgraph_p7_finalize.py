"""Phase P7: saving v2 outcomes and the flagged switch from v1 to v2 (docs/recovery/langgraph-all.md
§20, §26 P7; docs/recovery/29-langgraph-p7-finalize.md).

v2 runs go through the real ``ai_service.process_ai_run`` → ``ai_workflow_runner.run_v2`` →
graph → ``finalize_run`` on the test database. Only the model and the knowledge search are fakes.
"""
import asyncio
import json
from datetime import timedelta

import pytest
from sqlalchemy import func, select, update

from ai_fakes import FakeGateway
from app.ai_engine.workflow.nodes import proposal as p
from app.ai_engine.workflow.nodes.analyze import AnalysisOutput
from app.core import usage_policy as up
from app.core.config import settings
from app.models.ai import AIResponseORM, AIRunORM, AIStepORM, AISuggestedActionORM
from app.models.audit import NotificationORM
from app.models.base import utc_now
from app.models.ticket import TicketMessageORM, TicketORM
from app.models.usage import UsageEventORM, UsageRecordORM
from app.services import ai_service, ai_workflow_runner, usage_service
from app.services.rag_service import SearchOutcome

PW = "Password123!"


def run(coro):
    return asyncio.run(coro)


def q(session_factory, fn):
    async def _r():
        async with session_factory() as db:
            return await fn(db)
    return run(_r())


def kb_result(chunk="c1", score=0.9):
    return {"chunk_id": chunk, "document_id": f"DOC-{chunk}", "version_id": f"VER-{chunk}", "title": "Export guide",
            "source": "Export guide", "score": score, "content": "Exports are under Settings → Data → Export.",
            "citation": {"document_id": f"DOC-{chunk}", "version_id": f"VER-{chunk}", "chunk_id": chunk}}


class Retrieval:
    def __init__(self, outcome):
        self.outcome = outcome

    async def search(self, **kw):
        return self.outcome


def analysis(**kw):
    base = dict(category="technical", intent="export_data", requested_action="how_to", sentiment="neutral",
                urgency="low", language="en", missing_information=[], is_spam=False, recommends_human=False,
                confidence=0.95)
    return AnalysisOutput(**{**base, **kw})


REPLY_TEXT = "Open Settings → Data → Export [1]."
GOOD = {"analysis_v1": analysis(),
        "reply_v1": p.ReplyOutput(body=REPLY_TEXT, cited_indices=[1], confidence=0.9)}


@pytest.fixture()
def org(client):
    r = client.post("/organizations", json={"org_name": "Finalize Co", "admin_email": "owner@finalize.example.com",
                                            "admin_name": "Owner", "password": PW})
    assert r.status_code == 201, r.text
    body = r.json()
    body["h"] = {"Authorization": f"Bearer {body['access_token']}"}
    assert client.patch("/settings/plan", json={"monthly_ai_run_limit": 50}, headers=body["h"]).status_code == 200
    # These workflow tests describe review mode (every proposal waits for a person), which a company
    # can still choose; automatic mode, the default since 2026-12-25, has tests of its own.
    review = {"auto_resolve_enabled": False, "human_approval_threshold": "0.85", "auto_allowed_types": [],
              "auto_trigger_channels": ["widget"]}
    assert client.patch("/settings/ai", json=review, headers=body["h"]).status_code == 200
    return body


@pytest.fixture()
def v2(monkeypatch):
    """A recording broker, and fakes for the model and the knowledge search."""
    from app.services import ai_run_service

    sent = []
    monkeypatch.setattr(settings, "REDIS_URL", "redis://test-broker:6379/0")
    monkeypatch.setattr(ai_run_service, "dispatch", lambda run_id, *, countdown=None: sent.append(run_id) or True)
    executions: list[str] = []
    monkeypatch.setattr(ai_run_service, "dispatch_execution", lambda pid: executions.append(pid) or True)
    state = {"script": dict(GOOD), "retrieval": Retrieval(SearchOutcome([kb_result()], 1)), "gateways": [],
             "sent": sent, "executions": executions}

    def gateway(model, budget):
        gw = FakeGateway(state["script"])
        state["gateways"].append(gw)
        return gw
    monkeypatch.setattr(ai_workflow_runner, "workflow_gateway", gateway)
    monkeypatch.setattr(ai_workflow_runner, "workflow_retrieval", lambda sessions: state["retrieval"])
    return state


def new_ticket(client, org, title="Export broken", message="How do I export my data?") -> str:
    r = client.post("/tickets", json={"title": title, "message": message}, headers=org["h"])
    assert r.status_code == 201, r.text
    return r.json()["id"]


def start(session_factory, ticket_id, trigger="manual") -> str:
    out = q(session_factory, lambda db: ai_service.run_ai_on_ticket(db, ticket_id, trigger=trigger))
    assert out.get("run_id"), out
    return out["run_id"]


def process(session_factory, run_id, *, allow_retry=True) -> dict:
    return q(session_factory, lambda db: ai_service.process_ai_run(db, run_id, allow_retry=allow_retry))


def get(session_factory, model, *where):
    return q(session_factory, lambda db: _all(db, model, *where))


async def _all(db, model, *where):
    return (await db.execute(select(model).where(*where).order_by(model.created_at))).scalars().all()


def reserved(session_factory, org_id) -> int:
    return q(session_factory, lambda db: _reserved(db, org_id))


async def _reserved(db, org_id):
    return (await db.execute(select(UsageRecordORM.ai_runs_executed).where(
        UsageRecordORM.organization_id == org_id, UsageRecordORM.period == up.current_period()))).scalar_one()


# ── A complete v2 run ────────────────────────────────────────────────────────────────────────

def test_v2_run_saves_run_proposal_response_usage_and_notification(client, session_factory, org, v2):
    tid = new_ticket(client, org)
    run_id = start(session_factory, tid)
    out = process(session_factory, run_id)
    assert out["status"] == "completed" and out["final_decision"] == "customer_reply"

    [r] = get(session_factory, AIRunORM, AIRunORM.id == run_id)
    assert (r.prompt_tokens, r.completion_tokens, r.model_name) == (200, 40, settings.LLM_MODEL)  # 2 calls × fake usage
    assert r.graph_version.startswith("2.") and r.policy_version and "reply_v1" in r.prompt_version
    # A portal ticket has no message rows yet (its text is on the ticket): no cursor.
    assert r.context_cursor_message_id is None and r.duration_ms is not None and r.lease_expires_at is None
    assert r.outcome["status"] == "proposed" and "A1:not_automated" in r.outcome["approval_reasons"]
    assert r.outcome["evidence"][0]["chunk_id"] == "c1" and r.outcome["evidence"][0]["cited"] is True
    assert REPLY_TEXT not in json.dumps(r.outcome) and "export my data" not in json.dumps(r.outcome)

    [a] = get(session_factory, AISuggestedActionORM, AISuggestedActionORM.ticket_id == tid)
    assert (a.organization_id, a.environment, a.proposal_type, a.action_type) == (
        org["organization_id"], "production", "customer_reply", "draft_only")
    assert a.approval_status == "pending" and a.requires_approval is True and a.revision == 1
    assert a.payload["response"] == REPLY_TEXT and a.payload["citations"] == ["c1"]
    assert a.prompt_version == "reply_v1" and a.model_name == settings.LLM_MODEL
    assert abs((a.expires_at - a.created_at) - timedelta(hours=72)) < timedelta(minutes=1)
    assert a.context_ticket_status == "open" and a.context_cursor_message_id == r.context_cursor_message_id

    [resp] = get(session_factory, AIResponseORM, AIResponseORM.ai_run_id == run_id)
    assert resp.body == REPLY_TEXT and resp.organization_id == org["organization_id"]
    steps = get(session_factory, AIStepORM, AIStepORM.ai_run_id == run_id)
    assert steps and {s.organization_id for s in steps} == {org["organization_id"]} and {s.attempt for s in steps} == {1}

    [note] = get(session_factory, NotificationORM, NotificationORM.organization_id == org["organization_id"],
                 NotificationORM.type == "ai_review_needed")
    assert "customer reply" in note.body and "export" not in note.body.lower()

    [event] = get(session_factory, UsageEventORM, UsageEventORM.resource_id == run_id)
    assert event.billable is True and (event.prompt_tokens, event.completion_tokens) == (200, 40)
    assert reserved(session_factory, org["organization_id"]) == 1          # the reservation became the run


def test_api_keeps_its_shape_and_adds_the_new_fields(client, session_factory, org, v2):
    tid = new_ticket(client, org)
    run_id = start(session_factory, tid)
    process(session_factory, run_id)

    [action] = client.get(f"/ai/tickets/{tid}/suggested-actions", headers=org["h"]).json()
    v1_keys = {"id", "ai_run_id", "action_type", "payload", "risk_level", "requires_approval", "approval_status",
               "approved_at", "rejected_at", "created_at"}
    assert v1_keys <= set(action)
    assert action["proposal_type"] == "customer_reply" and action["expires_at"] and action["revision"] == 1
    run_body = client.get(f"/ai/runs/{run_id}", headers=org["h"]).json()
    assert {"id", "ticket_id", "status", "final_decision", "confidence", "risk_level", "response_body",
            "citations"} <= set(run_body)
    assert run_body["response_body"] == REPLY_TEXT and run_body["citations"]["chunk_ids"] == ["c1"]
    assert run_body["graph_version"].startswith("2.") and run_body["outcome"]["status"] == "proposed"
    listed = client.get(f"/ai/tickets/{tid}/runs", headers=org["h"]).json()
    assert listed[0]["id"] == run_id and listed[0]["trigger"] == "manual"


def test_a_v2_proposal_works_with_the_existing_approve_and_execute(client, session_factory, org, v2):
    from ai_fakes import seed_document

    seed_document(session_factory, org["organization_id"], "DOC-c1", "VER-c1")   # the cited document is live
    tid = new_ticket(client, org)
    process(session_factory, start(session_factory, tid))
    [action] = client.get(f"/ai/tickets/{tid}/suggested-actions", headers=org["h"]).json()
    assert client.post(f"/ai/actions/{action['id']}/approve", headers=org["h"]).status_code == 200
    assert client.post(f"/ai/actions/{action['id']}/execute", headers=org["h"]).status_code == 200
    bodies = [m.body for m in get(session_factory, TicketMessageORM, TicketMessageORM.ticket_id == tid)]
    assert REPLY_TEXT in bodies


# ── Outcome statuses and billing (D17) ───────────────────────────────────────────────────────

def test_handoff_is_needs_review_with_a_template_note(client, session_factory, org, v2):
    from app.ai_engine.workflow.llm_gateway import LLMCallFailed

    v2["script"]["analysis_v1"] = LLMCallFailed("ai_rate_limited", retryable=True)
    tid = new_ticket(client, org)
    run_id = start(session_factory, tid)
    assert process(session_factory, run_id)["status"] == "needs_review"
    [a] = get(session_factory, AISuggestedActionORM, AISuggestedActionORM.ticket_id == tid)
    assert (a.proposal_type, a.action_type, a.prompt_version, a.model_name) == (
        "internal_note", "add_internal_note", "template", None)
    [event] = get(session_factory, UsageEventORM, UsageEventORM.resource_id == run_id)
    assert event.billable is True


def test_spam_is_no_action_billable_without_a_proposal(client, session_factory, org, v2):
    v2["script"]["analysis_v1"] = analysis(is_spam=True, confidence=0.99)
    tid = new_ticket(client, org, title="WIN A PRIZE", message="click here")
    run_id = start(session_factory, tid)
    assert process(session_factory, run_id)["status"] == "no_action"
    assert get(session_factory, AISuggestedActionORM, AISuggestedActionORM.ticket_id == tid) == []
    [event] = get(session_factory, UsageEventORM, UsageEventORM.resource_id == run_id)
    assert event.billable is True and reserved(session_factory, org["organization_id"]) == 1


def test_a_skipped_run_gives_its_reservation_back(client, session_factory, org, v2):
    tid = new_ticket(client, org)
    run_id = start(session_factory, tid)
    assert client.post(f"/tickets/{tid}/close", headers=org["h"]).status_code == 200
    assert process(session_factory, run_id)["status"] == "skipped"
    assert reserved(session_factory, org["organization_id"]) == 0
    assert get(session_factory, UsageEventORM, UsageEventORM.resource_id == run_id) == []
    assert v2["gateways"][0].calls == []


# ── Supersession, staleness, takeover, atomicity ─────────────────────────────────────────────

def test_a_newer_proposal_supersedes_the_pending_one(client, session_factory, org, v2):
    tid = new_ticket(client, org)
    process(session_factory, start(session_factory, tid))
    process(session_factory, start(session_factory, tid))
    first, second = get(session_factory, AISuggestedActionORM, AISuggestedActionORM.ticket_id == tid)
    assert (first.approval_status, first.superseded_by_id) == ("superseded", second.id)
    assert second.approval_status == "pending"
    # A superseded proposal can no longer be approved.
    assert client.post(f"/ai/actions/{first.id}/approve", headers=org["h"]).status_code >= 400


def _wrap_finalize(monkeypatch, before):
    original = ai_workflow_runner.finalize_run

    async def wrapped(db, **kw):
        await before(kw["run_id"])
        return await original(db, **kw)
    monkeypatch.setattr(ai_workflow_runner, "finalize_run", wrapped)


def test_a_message_during_the_run_makes_the_proposal_stale_and_reruns(client, session_factory, org, v2, monkeypatch):
    tid = new_ticket(client, org)

    async def customer_writes(run_id):
        async with session_factory() as db:
            db.add(TicketMessageORM(ticket_id=tid, sender_type="customer", body="Actually, I also need CSV.",
                                    is_internal=False))
            await db.commit()
    _wrap_finalize(monkeypatch, customer_writes)
    run_id = start(session_factory, tid)
    process(session_factory, run_id)

    [a] = get(session_factory, AISuggestedActionORM, AISuggestedActionORM.ticket_id == tid)
    assert (a.approval_status, a.error_code) == ("stale", "stale_at_finalize")
    assert get(session_factory, NotificationORM, NotificationORM.type == "ai_review_needed") == []
    runs = get(session_factory, AIRunORM, AIRunORM.ticket_id == tid)
    assert [r.status for r in runs] == ["completed", "queued"] and runs[1].trigger == "rerun"
    assert runs[1].id in v2["sent"]


def test_a_run_canceled_while_working_keeps_nothing(client, session_factory, org, v2, monkeypatch):
    tid = new_ticket(client, org)

    async def cancel(run_id):
        async with session_factory() as db:
            await db.execute(update(AIRunORM).where(AIRunORM.id == run_id).values(status="canceled"))
            await db.commit()
    _wrap_finalize(monkeypatch, cancel)
    run_id = start(session_factory, tid)
    assert process(session_factory, run_id)["status"] == "canceled"
    assert get(session_factory, AISuggestedActionORM, AISuggestedActionORM.ticket_id == tid) == []
    assert get(session_factory, AIResponseORM, AIResponseORM.ai_run_id == run_id) == []
    assert get(session_factory, UsageEventORM, UsageEventORM.resource_id == run_id) == []


def test_finalize_is_all_or_nothing(client, session_factory, org, v2, monkeypatch):
    async def ledger_down(*args, **kwargs):
        raise RuntimeError("ledger unavailable")
    monkeypatch.setattr(usage_service, "record_ai_run", ledger_down)
    tid = new_ticket(client, org)
    run_id = start(session_factory, tid)
    out = process(session_factory, run_id)

    # Nothing of the attempt was kept: no proposal, no response, and the older state stands.
    assert get(session_factory, AISuggestedActionORM, AISuggestedActionORM.ticket_id == tid) == []
    assert get(session_factory, AIResponseORM, AIResponseORM.ai_run_id == run_id) == []
    [r] = get(session_factory, AIRunORM, AIRunORM.id == run_id)
    assert r.status == out["status"] == "failed" and r.error_code == "ai_run_failed"
    assert r.outcome is None and r.graph_version is None
    assert reserved(session_factory, org["organization_id"]) == 0        # failed runs give the unit back


def test_a_crashing_workflow_fails_the_run_without_a_proposal(client, session_factory, org, v2):
    # A bug (not a model failure) in a node: the graph raises. Placed in generation, which runs
    # alone: a crash beside a parallel branch cancels that branch's journal write, which in the
    # test's single shared SQLite connection would close the whole in-memory database.
    v2["script"]["reply_v1"] = RuntimeError("unexpected bug")
    tid = new_ticket(client, org)
    run_id = start(session_factory, tid)
    assert process(session_factory, run_id)["status"] == "failed"
    assert get(session_factory, AISuggestedActionORM, AISuggestedActionORM.ticket_id == tid) == []


# ── Tenancy ──────────────────────────────────────────────────────────────────────────────────

def test_closing_an_organization_purges_its_ai_rows(client, session_factory, org, v2):
    from app.services.organization_lifecycle_service import finalize_closure

    tid = new_ticket(client, org)
    process(session_factory, start(session_factory, tid))
    oid = org["organization_id"]

    async def counts(db):
        return [(await db.execute(select(func.count()).select_from(m).where(m.organization_id == oid))).scalar_one()
                for m in (AIRunORM, AIStepORM, AISuggestedActionORM, AIResponseORM)]
    assert all(q(session_factory, counts))

    async def close(db):
        from app.models.org import OrganizationORM

        await db.execute(update(OrganizationORM).where(OrganizationORM.id == oid).values(status="closing"))
        await db.commit()
        return await finalize_closure(db, oid, actor_admin_id=None)
    result = q(session_factory, close)
    assert result.get("ai_runs_deleted", 1) >= 1, result
    assert q(session_factory, counts) == [0, 0, 0, 0]
