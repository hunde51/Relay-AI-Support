"""Tests for Phase 2 endpoints: dashboard, customers, analytics, settings, AI, assign."""
import pytest


@pytest.fixture()
def auth_headers(client):
    resp = client.post(
        "/organizations",
        json={
            "org_name": "Phase2 Org",
            "admin_email": "phase2@example.com",
            "admin_name": "Admin",
            "password": "Password123!",
        },
    )
    assert resp.status_code == 201
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


# ── Dashboard ─────────────────────────────────────────────────────────────────

def test_dashboard_summary(client, auth_headers):
    response = client.get("/dashboard/summary", headers=auth_headers)
    assert response.status_code == 200
    data = response.json()
    assert "total_tickets" in data
    assert "open_tickets" in data
    assert "resolved_today" in data


def test_dashboard_ticket_volume(client, auth_headers):
    response = client.get("/dashboard/ticket-volume", headers=auth_headers)
    assert response.status_code == 200
    assert isinstance(response.json(), list)


def test_dashboard_ai_performance(client, auth_headers):
    response = client.get("/dashboard/ai-performance", headers=auth_headers)
    assert response.status_code == 200
    data = response.json()
    assert "total_runs" in data
    assert "auto_resolution_rate" in data


def test_dashboard_recent_activity(client, auth_headers):
    client.post("/tickets", json={"title": "Activity test", "message": "msg"}, headers=auth_headers)
    response = client.get("/dashboard/recent-activity", headers=auth_headers)
    assert response.status_code == 200
    assert isinstance(response.json(), list)


# ── Ticket assign ─────────────────────────────────────────────────────────────

def test_ticket_assign(client, auth_headers):
    """doc 14: a made-up user id is refused (422 invalid_assignee); a real admin is accepted."""
    ticket = client.post("/tickets", json={"title": "Assign test", "message": "help"}, headers=auth_headers).json()
    tid = ticket["id"]
    response = client.post(f"/tickets/{tid}/assign", json={"assignee_id": "USR-FAKE001"}, headers=auth_headers)
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "invalid_assignee"

    me = client.get("/tickets/assignees", headers=auth_headers).json()[0]
    response = client.post(f"/tickets/{tid}/assign", json={"assignee_id": me["id"]}, headers=auth_headers)
    assert response.status_code == 200
    assert response.json()["assignee_id"] == me["id"]


def test_ticket_list_filters_extended(client, auth_headers):
    client.post("/tickets", json={"title": "Old ticket", "message": "msg"}, headers=auth_headers)
    response = client.get("/tickets?sort=created_at_asc", headers=auth_headers)
    assert response.status_code == 200
    assert "items" in response.json()


# ── Customers ─────────────────────────────────────────────────────────────────

def test_customer_crud(client, auth_headers):
    create = client.post("/customers", json={"name": "Alice", "email": "alice@example.com", "company": "Acme"}, headers=auth_headers)
    assert create.status_code == 201
    cid = create.json()["id"]

    get = client.get(f"/customers/{cid}", headers=auth_headers)
    assert get.status_code == 200
    assert get.json()["email"] == "alice@example.com"

    lst = client.get("/customers", headers=auth_headers)
    assert lst.status_code == 200
    # doc 15: paginated {items, total, page, page_size, pages}
    assert any(c["id"] == cid for c in lst.json()["items"])


def test_customer_tickets_and_timeline(client, auth_headers):
    cust = client.post("/customers", json={"name": "Bob", "email": "bob@example.com"}, headers=auth_headers).json()
    cid = cust["id"]

    tickets_resp = client.get(f"/customers/{cid}/tickets", headers=auth_headers)
    assert tickets_resp.status_code == 200
    assert isinstance(tickets_resp.json()["items"], list)  # doc 15: paginated

    timeline_resp = client.get(f"/customers/{cid}/timeline", headers=auth_headers)
    assert timeline_resp.status_code == 200
    assert isinstance(timeline_resp.json()["items"], list)  # doc 15: paginated


def test_customer_not_found(client, auth_headers):
    assert client.get("/customers/not-exist", headers=auth_headers).status_code == 404


# ── Analytics ─────────────────────────────────────────────────────────────────

def test_analytics_endpoints(client, auth_headers):
    for path in [
        "/analytics/categories",
        "/analytics/resolution-trend",
        "/analytics/auto-resolution-rate",
        "/analytics/peak-hours",
        "/analytics/sla-performance",
        "/analytics/agent-performance",
    ]:
        resp = client.get(path, headers=auth_headers)
        assert resp.status_code == 200, f"{path} returned {resp.status_code}"


# ── Settings ──────────────────────────────────────────────────────────────────

def test_settings_workspace(client, auth_headers):
    resp = client.get("/settings/workspace", headers=auth_headers)
    assert resp.status_code == 200
    data = resp.json()
    assert "name" in data

    patch = client.patch("/settings/workspace", json={"name": "Updated Org"}, headers=auth_headers)
    assert patch.status_code == 200
    assert patch.json()["name"] == "Updated Org"


def test_settings_ai(client, auth_headers):
    resp = client.get("/settings/ai", headers=auth_headers)
    assert resp.status_code == 200
    assert "ai_enabled" in resp.json()

    patch = client.patch("/settings/ai", json={"auto_resolve_enabled": True}, headers=auth_headers)
    assert patch.status_code == 200
    assert patch.json()["auto_resolve_enabled"] is True


def test_settings_notifications(client, auth_headers):
    resp = client.get("/settings/notifications", headers=auth_headers)
    assert resp.status_code == 200
    assert "email_digest_enabled" in resp.json()

    patch = client.patch("/settings/notifications", json={"slack_alerts_enabled": True}, headers=auth_headers)
    assert patch.status_code == 200
    assert patch.json()["slack_alerts_enabled"] is True


def test_settings_integrations(client, auth_headers):
    resp = client.get("/settings/integrations", headers=auth_headers)
    assert resp.status_code == 200
    assert isinstance(resp.json(), list)


# ── Knowledge ─────────────────────────────────────────────────────────────────

def test_knowledge_sources(client, auth_headers):
    create = client.post("/knowledge/sources?name=Help+Docs&source_type=manual_upload", headers=auth_headers)
    assert create.status_code == 201
    assert create.json()["name"] == "Help Docs"

    lst = client.get("/knowledge/sources", headers=auth_headers)
    assert lst.status_code == 200
    assert isinstance(lst.json(), list)


def test_knowledge_documents(client, auth_headers):
    lst = client.get("/knowledge/documents", headers=auth_headers)
    assert lst.status_code == 200
    assert isinstance(lst.json(), list)


def test_knowledge_chunk_not_found(client, auth_headers):
    assert client.get("/knowledge/chunks/not-exist", headers=auth_headers).status_code == 404


# ── AI endpoints ──────────────────────────────────────────────────────────────

def test_ai_run_not_found(client, auth_headers):
    resp = client.get("/ai/runs/not-exist", headers=auth_headers)
    assert resp.status_code == 404


def test_ai_tool_calls_empty(client, auth_headers):
    resp = client.get("/ai/runs/not-exist/tool-calls", headers=auth_headers)
    assert resp.status_code in (200, 404)
