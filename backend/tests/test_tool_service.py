import asyncio
import pytest
from sqlalchemy import select


@pytest.fixture()
def auth_headers(client):
    resp = client.post(
        "/organizations",
        json={
            "org_name": "Tool Org",
            "admin_email": "tool-admin@example.com",
            "admin_name": "Admin",
            "password": "Password123!",
        },
    )
    assert resp.status_code == 201
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def test_invoke_get_ticket_persists_call(client, session_factory, auth_headers):
    create = client.post("/tickets", json={"title": "ToolTest", "message": "Please help"}, headers=auth_headers)
    assert create.status_code == 201
    tid = create.json()["id"]

    resp = client.post("/ai/tools/get_ticket/invoke", json={"ticket_id": tid}, headers=auth_headers)
    assert resp.status_code == 200
    data = resp.json()
    assert "ticket" in data and data["ticket"]["id"] == tid

    async def _check():
        async with session_factory() as db:
            from app.db.models import AIToolCallORM
            result = await db.execute(select(AIToolCallORM).where(AIToolCallORM.tool_name == "get_ticket"))
            calls = result.scalars().all()
            assert len(calls) >= 1
            call = calls[-1]
            assert call.status == "completed"
            assert call.result and "ticket" in call.result

    asyncio.run(_check())


def test_write_and_controlled_tools_are_not_available_over_http(client, session_factory, auth_headers):
    """Doc 30 (D18): over HTTP the tool API only reads. Ticket changes go through the ticket
    endpoints (as the person) or through approved AI proposals."""
    create = client.post("/tickets", json={"title": "ResolveTest", "message": "Please resolve"}, headers=auth_headers)
    assert create.status_code == 201
    tid = create.json()["id"]

    for tool in ("resolve_ticket", "send_customer_reply", "create_internal_note", "update_ticket_status",
                 "check_policy"):
        resp = client.post(f"/ai/tools/{tool}/invoke", json={"ticket_id": tid}, headers=auth_headers)
        assert resp.status_code == 404, (tool, resp.text)
        assert resp.json()["detail"]["code"] == "tool_not_available"
    listed = {t["name"] for t in client.get("/ai/tools", headers=auth_headers).json()}
    assert "get_ticket" in listed and "draft_customer_reply" in listed
    assert not listed & {"resolve_ticket", "send_customer_reply", "create_internal_note", "check_policy"}
    assert client.get(f"/tickets/{tid}", headers=auth_headers).json()["status"] == "open"

    async def _check():
        async with session_factory() as db:
            from app.db.models import AISuggestedActionORM
            res = await db.execute(select(AISuggestedActionORM).where(AISuggestedActionORM.ticket_id == tid))
            assert res.scalars().all() == []

    asyncio.run(_check())
