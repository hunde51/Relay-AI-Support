"""The AI answers from the knowledge base by default (owner decision 2026-12-25).

A company that changed nothing: when the AI is at least 70 % sure (and every safety rule passes) it
answers the customer by itself; below that it does not answer and hands the ticket to the team.
Runs go through the real graph and ``finalize_run``; the model and the knowledge search are fakes.
"""
import pytest

from app.ai_engine.workflow.nodes import proposal as p
from app.core.config import settings
from app.models.audit import NotificationORM
from app.models.ticket import TicketORM
from app.services import ai_command_service as commands
from test_langgraph_p10_auto import SUPPORTED, ai_messages, count, execute, newest
from test_langgraph_p11_channels import api_key, runs, v1_ticket
from test_langgraph_p7_finalize import GOOD, PW, Retrieval, kb_result, new_ticket, process, q, start, v2  # noqa: F401
from app.services.rag_service import SearchOutcome


@pytest.fixture()
def company(client, monkeypatch):
    """A new company with the default AI settings (nothing patched)."""
    r = client.post("/organizations", json={"org_name": "Default Co", "admin_email": "owner@default.example.com",
                                            "admin_name": "Owner", "password": PW})
    assert r.status_code == 201, r.text
    body = r.json()
    body["h"] = {"Authorization": f"Bearer {body['access_token']}"}
    assert client.patch("/settings/plan", json={"monthly_ai_run_limit": 50}, headers=body["h"]).status_code == 200

    async def _fresh(*_):
        return None
    monkeypatch.setattr(commands, "staleness", _fresh)          # the fake document is not in the database
    return body


def answer(v2, confidence):  # noqa: F811
    """A strong knowledge-base answer, written with this confidence, that the check confirms."""
    v2["retrieval"] = Retrieval(SearchOutcome([kb_result()], 1))
    v2["script"].update(GOOD, grounding_v1=SUPPORTED,
                        reply_v1=p.ReplyOutput(body="Open Settings → Data → Export [1].", cited_indices=[1],
                                               confidence=confidence))


def run_once(client, session_factory, company):
    tid = new_ticket(client, company)
    process(session_factory, start(session_factory, tid))
    return tid, newest(session_factory, tid)


def notices(session_factory, company, kind):
    return count(session_factory, NotificationORM, NotificationORM.organization_id == company["organization_id"],
                 NotificationORM.type == kind)


def test_defaults_shown_in_settings(client, company):
    body = client.get("/settings/ai", headers=company["h"]).json()
    assert (body["auto_execution_available"], body["auto_resolve_enabled"], body["human_approval_threshold"],
            body["auto_allowed_types"], body["auto_trigger_channels"]) == \
        (True, True, "0.70", ["customer_reply"], ["widget", "api"])


@pytest.mark.parametrize("confidence", [0.95, 0.70])
def test_confident_answers_go_to_the_customer(client, session_factory, company, v2, confidence):  # noqa: F811
    answer(v2, confidence)
    tid, a = run_once(client, session_factory, company)
    assert a.proposal_type == "customer_reply" and not a.requires_approval, a.approval_reasons
    assert v2["executions"] == [a.id]
    assert execute(session_factory, a.id)["status"] == "executed"
    [reply] = ai_messages(session_factory, tid)
    assert not reply.is_internal and reply.body.startswith("Open Settings → Data → Export")
    assert notices(session_factory, company, "ai_handover") == notices(session_factory, company, "ai_review_needed") == 0


def test_an_answer_that_would_resolve_is_sent_and_the_ticket_stays_open(client, session_factory, company, v2):  # noqa: F811
    """Resolving after a reply is off by default: the answer goes out, the customer can still reply."""
    answer(v2, 0.95)
    v2["script"]["reply_v1"] = p.ReplyOutput(body="Open Settings → Data → Export [1].", cited_indices=[1],
                                             confidence=0.95, suggests_resolution=True)
    tid, a = run_once(client, session_factory, company)
    assert not a.requires_approval and a.payload["then_status"] == "resolved", a.approval_reasons
    assert execute(session_factory, a.id)["status"] == "executed"
    [reply] = ai_messages(session_factory, tid)
    assert not reply.is_internal
    assert q(session_factory, lambda db: db.get(TicketORM, tid)).status == "waiting_on_customer"


def test_below_70_percent_the_team_answers(client, session_factory, company, v2):  # noqa: F811
    answer(v2, 0.69)
    tid, a = run_once(client, session_factory, company)
    assert a.proposal_type == "internal_note" and not a.requires_approval
    assert "handover" in a.approval_reasons and "A4:low_confidence" in a.approval_reasons
    assert execute(session_factory, a.id)["status"] == "executed"
    [note] = ai_messages(session_factory, tid)
    assert note.is_internal                                             # the customer gets nothing from the AI
    assert "its confidence (69%) is below your 70% threshold" in note.body
    assert "Open Settings" not in note.body                             # the unsent draft is not passed on
    assert notices(session_factory, company, "ai_handover") == 1
    assert notices(session_factory, company, "ai_review_needed") == 0   # nothing waits for approval
    assert q(session_factory, lambda db: db.get(TicketORM, tid)).status == "open"   # still the team's to answer


def test_a_stricter_company_threshold_is_used(client, session_factory, company, v2):  # noqa: F811
    r = client.patch("/settings/ai", json={"human_approval_threshold": "0.90"}, headers=company["h"])
    assert r.status_code == 200
    answer(v2, 0.85)
    tid, a = run_once(client, session_factory, company)
    assert "handover" in a.approval_reasons
    execute(session_factory, a.id)
    [note] = ai_messages(session_factory, tid)
    assert note.is_internal and "its confidence (85%) is below your 90% threshold" in note.body


def test_answers_switched_off_hand_over_and_say_why(client, session_factory, company, v2):  # noqa: F811
    r = client.patch("/settings/ai", json={"auto_allowed_types": []}, headers=company["h"])
    assert r.status_code == 200
    answer(v2, 0.95)
    tid, a = run_once(client, session_factory, company)
    assert "handover" in a.approval_reasons
    execute(session_factory, a.id)
    [note] = ai_messages(session_factory, tid)
    assert note.is_internal and "automatic answers of this kind are turned off in Settings → AI" in note.body
    assert "not set to happen automatically" not in note.body


def test_review_mode_still_waits_for_approval(client, session_factory, company, v2):  # noqa: F811
    """A company that switches automatic answers off: every draft waits for a person, as before."""
    assert client.patch("/settings/ai", json={"auto_resolve_enabled": False}, headers=company["h"]).status_code == 200
    answer(v2, 0.95)
    tid, a = run_once(client, session_factory, company)
    assert a.proposal_type == "customer_reply" and a.requires_approval and "handover" not in a.approval_reasons
    assert v2["executions"] == [] and ai_messages(session_factory, tid) == []
    assert notices(session_factory, company, "ai_review_needed") == 1


def test_the_platform_switch_still_stops_everything(client, session_factory, company, v2, monkeypatch):  # noqa: F811
    monkeypatch.setattr(settings, "AI_AUTO_EXECUTION_ENABLED", False)
    answer(v2, 0.95)
    tid, a = run_once(client, session_factory, company)
    assert a.requires_approval and "handover" not in a.approval_reasons   # waits for a person, nothing sent
    assert v2["executions"] == [] and ai_messages(session_factory, tid) == []


def test_api_tickets_start_the_ai_by_default(client, session_factory, company, v2):  # noqa: F811
    tid = v1_ticket(client, api_key(client, company))
    assert len(runs(session_factory, tid)) == 1
