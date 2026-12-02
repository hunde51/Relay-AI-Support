import pytest
from app.db.seed import DEFAULT_ORG_ID


@pytest.mark.asyncio
async def test_create_ticket_and_run_ai(client, session_factory):
    signup = client.post(
        "/organizations",
        json={
            "org_name": "E2E Org",
            "admin_email": "e2e@example.com",
            "admin_name": "E2E User",
            "password": "Password123!",
        },
    )
    assert signup.status_code == 201
    headers = {"Authorization": f"Bearer {signup.json()['access_token']}"}

    # create ticket
    payload = {"title": "E2E Ticket", "message": "Please help"}
    resp = client.post("/tickets", json=payload, headers=headers)
    assert resp.status_code in (200, 201)
    ticket = resp.json()

    # run AI
    resp2 = client.post(f"/ai/tickets/{ticket['id']}/run", headers=headers)
    assert resp2.status_code == 200
    body = resp2.json()
    assert "run_id" in body
