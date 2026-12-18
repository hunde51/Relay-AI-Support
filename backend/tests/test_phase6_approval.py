"""Approving, rejecting and executing AI proposals over the API.

Doc 30 (LangGraph P8): proposals come from AI runs (the tool API no longer creates them, D18), and
decisions on an already-decided proposal answer 409 with a code instead of 404 / 400.
"""
import asyncio

import pytest
from sqlalchemy import select

from ai_fakes import seed_proposal


@pytest.fixture()
def org(client):
    resp = client.post(
        "/organizations",
        json={
            "org_name": "Approval Org",
            "admin_email": "approval@example.com",
            "admin_name": "Admin",
            "password": "Password123!",
        },
    )
    assert resp.status_code == 201
    body = resp.json()
    body["h"] = {"Authorization": f"Bearer {body['access_token']}"}
    return body


def proposal(client, session_factory, org, title="ApproveTest", **kw):
    create = client.post("/tickets", json={"title": title, "message": "Help"}, headers=org["h"])
    assert create.status_code == 201
    tid = create.json()["id"]
    return tid, seed_proposal(session_factory, org["organization_id"], tid, **kw)


def code(resp):
    return resp.json()["detail"]["code"]


def test_approve_pending_action(client, session_factory, org):
    tid, action_id = proposal(client, session_factory, org)

    resp2 = client.post(f"/ai/actions/{action_id}/approve", json={}, headers=org["h"])
    assert resp2.status_code == 200
    assert resp2.json()["approval_status"] == "approved"

    actions = client.get(f"/ai/tickets/{tid}/suggested-actions", headers=org["h"]).json()
    assert any(a["id"] == action_id and a["approval_status"] == "approved" for a in actions)


def test_approve_already_approved_returns_409(client, session_factory, org):
    _, action_id = proposal(client, session_factory, org, "DoubleApprove")

    assert client.post(f"/ai/actions/{action_id}/approve", json={}, headers=org["h"]).status_code == 200
    again = client.post(f"/ai/actions/{action_id}/approve", json={}, headers=org["h"])
    assert again.status_code == 409 and code(again) == "proposal_already_decided"


def test_reject_pending_action(client, session_factory, org):
    _, action_id = proposal(client, session_factory, org, "RejectTest")

    resp2 = client.post(f"/ai/actions/{action_id}/reject", json={}, headers=org["h"])
    assert resp2.status_code == 200
    assert resp2.json()["approval_status"] == "rejected"


def test_reject_already_rejected_returns_409(client, session_factory, org):
    _, action_id = proposal(client, session_factory, org, "DoubleReject")

    assert client.post(f"/ai/actions/{action_id}/reject", json={}, headers=org["h"]).status_code == 200
    again = client.post(f"/ai/actions/{action_id}/reject", json={}, headers=org["h"])
    assert again.status_code == 409 and code(again) == "proposal_already_decided"


def test_execute_rejected_action_fails(client, session_factory, org):
    _, action_id = proposal(client, session_factory, org, "ExecRejected")

    assert client.post(f"/ai/actions/{action_id}/reject", json={}, headers=org["h"]).status_code == 200

    resp2 = client.post(f"/ai/actions/{action_id}/execute", json={}, headers=org["h"])
    assert resp2.status_code == 409 and code(resp2) == "proposal_not_executable"
    assert resp2.json()["detail"]["status"] == "rejected"


def test_execute_double_fails(client, session_factory, org):
    _, action_id = proposal(client, session_factory, org, "DoubleExec")

    assert client.post(f"/ai/actions/{action_id}/approve", json={}, headers=org["h"]).status_code == 200
    assert client.post(f"/ai/actions/{action_id}/execute", json={}, headers=org["h"]).status_code == 200

    resp2 = client.post(f"/ai/actions/{action_id}/execute", json={}, headers=org["h"])
    assert resp2.status_code == 409 and code(resp2) == "proposal_already_executed"


def test_execute_resolve_action_works(client, session_factory, org):
    """A reply that also resolves the ticket (the v2 form of v1's "resolve")."""
    tid, action_id = proposal(client, session_factory, org, "ExecResolve", payload={"then_status": "resolved"})

    assert client.post(f"/ai/actions/{action_id}/approve", json={}, headers=org["h"]).status_code == 200

    exec_resp = client.post(f"/ai/actions/{action_id}/execute", json={}, headers=org["h"])
    assert exec_resp.status_code == 200
    assert exec_resp.json()["status"] == "resolved"

    ticket = client.get(f"/tickets/{tid}", headers=org["h"]).json()
    assert ticket["status"] == "resolved"


def test_suggested_actions_include_ai_run_id(client, session_factory, org):
    tid, _ = proposal(client, session_factory, org, "AiRunIdTest")

    actions = client.get(f"/ai/tickets/{tid}/suggested-actions", headers=org["h"]).json()
    assert len(actions) >= 1
    assert "ai_run_id" in actions[0]
    assert actions[0]["ai_run_id"] is not None


def test_execute_without_approval_fails(client, session_factory, org):
    _, action_id = proposal(client, session_factory, org, "NoApprove")

    resp2 = client.post(f"/ai/actions/{action_id}/execute", json={}, headers=org["h"])
    assert resp2.status_code == 409 and code(resp2) == "proposal_not_approved"


def test_approval_creates_audit_log(client, session_factory, org):
    _, action_id = proposal(client, session_factory, org, "AuditApprove")

    assert client.post(f"/ai/actions/{action_id}/approve", json={}, headers=org["h"]).status_code == 200

    async def _check():
        async with session_factory() as db:
            from app.db.models import AuditLogORM
            result = await db.execute(
                select(AuditLogORM).where(
                    AuditLogORM.resource_type == "ai_suggested_action",
                    AuditLogORM.resource_id == action_id,
                )
            )
            logs = result.scalars().all()
            assert any(log.action == "approve" for log in logs)

    asyncio.run(_check())
