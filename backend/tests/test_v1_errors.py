"""Every /v1 error has one ``error`` object (code, message, status, request_id); ``detail`` is unchanged."""
import pytest
from sqlalchemy import update

from app.core.config import settings
from app.models.org import OrganizationORM
from app.services import rag_service
from test_langgraph_p11_channels import api_key, v1_ticket
from test_langgraph_p7_finalize import org, q, v2  # noqa: F401

ALL = ("tickets:read", "tickets:write", "customers:read", "customers:write", "knowledge:read")


def err(r, status, code):
    assert r.status_code == status, r.text
    body = r.json()
    e = body["error"]
    assert (e["code"], e["status"]) == (code, status), body
    assert e["message"] and e["request_id"], body
    assert r.headers["X-Request-Id"] == e["request_id"], "the header and the body name the same request"
    assert "detail" in body
    return body


def test_authentication_errors(client, org):  # noqa: F811
    b = err(client.get("/v1/knowledge/documents"), 401, "api_key_required")
    assert b["detail"] == "X-API-Key required" and b["error"]["message"] == "X-API-Key required"
    b = err(client.get("/v1/knowledge/documents", headers={"X-API-Key": "relayai_live_nope"}), 401, "invalid_api_key")
    assert b["detail"] == "Invalid, expired or revoked API key"


def test_missing_scope_names_the_scope(client, org):  # noqa: F811
    key = api_key(client, org, scopes=("knowledge:read",))
    b = err(client.post("/v1/tickets", json={"title": "t", "message": "m"}, headers=key), 403, "missing_scope")
    assert b["error"]["scope"] == "tickets:write" and b["detail"] == "tickets:write scope required"


def test_suspended_company(client, session_factory, org):  # noqa: F811
    key = api_key(client, org, scopes=ALL)

    async def suspend(db):
        await db.execute(update(OrganizationORM).where(OrganizationORM.id == org["organization_id"]).values(status="suspended"))
        await db.commit()
    q(session_factory, suspend)
    err(client.get("/v1/knowledge/documents", headers=key), 403, "organization_suspended")


def test_not_found_errors(client, org):  # noqa: F811
    key = api_key(client, org, scopes=ALL)
    b = err(client.get("/v1/tickets/TKT-NOPE", headers=key), 404, "ticket_not_found")
    assert b["detail"] == "Ticket not found"
    err(client.post("/v1/tickets/TKT-NOPE/messages", json={"body": "x"}, headers=key), 404, "ticket_not_found")
    b = err(client.get("/v1/customers/CUS-NOPE", headers=key), 404, "customer_not_found")
    assert b["detail"]["code"] == "customer_not_found"
    err(client.post("/v1/knowledge/search", json={"query": "q", "source_id": "SRC-NOPE"}, headers=key), 404, "source_not_found")
    err(client.get("/v1/nothing-here", headers=key), 404, "not_found")


def test_conflicts_carry_their_extra_fields(client, org, v2):  # noqa: F811
    key = api_key(client, org, scopes=ALL)
    first = client.post("/v1/customers", json={"email": "a@example.com"}, headers=key).json()["id"]
    other = client.post("/v1/customers", json={"email": "b@example.com"}, headers=key).json()["id"]
    b = err(client.patch(f"/v1/customers/{other}", json={"email": "a@example.com"}, headers=key), 409, "customer_exists")
    assert b["error"]["customer_id"] == first
    tid = v1_ticket(client, key)
    for s in ("resolved", "closed"):
        client.patch(f"/tickets/{tid}", json={"status": s}, headers=org["h"])
    err(client.post(f"/v1/tickets/{tid}/messages", json={"body": "x"}, headers=key), 409, "ticket_closed")


@pytest.mark.parametrize("method,path,body,fields", [
    ("post", "/v1/tickets", {"title": "", "message": "x", "priority": "urgent"}, {"title", "priority"}),
    ("post", "/v1/knowledge/search", {"query": "", "top_k": 50}, {"query", "top_k"}),
    ("post", "/v1/customers", {"email": ""}, {"email"}),
    ("get", "/v1/customers?page_size=101", None, {"page_size"}),
])
def test_validation_errors_name_each_field(client, org, method, path, body, fields):  # noqa: F811
    key = api_key(client, org, scopes=ALL)
    r = getattr(client, method)(path, headers=key, **({"json": body} if body is not None else {}))
    b = err(r, 422, "validation_error")
    assert fields <= set(b["error"]["field_errors"]) and b["detail"]["field_errors"] == b["error"]["field_errors"]


def test_rate_limit_and_quota(client, org, monkeypatch):  # noqa: F811
    monkeypatch.setattr(settings, "API_KEY_RATE_LIMIT_TEST_PER_MINUTE", 1)
    key = api_key(client, org, "test", scopes=ALL)
    client.get("/v1/knowledge/documents", headers=key)
    r = client.get("/v1/knowledge/documents", headers=key)
    b = err(r, 429, "rate_limit_exceeded")
    assert b["detail"] == "rate_limit_exceeded" and b["error"]["retry_after"] == int(r.headers["Retry-After"]) > 0

    assert client.patch("/settings/plan", json={"monthly_api_request_limit": 1}, headers=org["h"]).status_code == 200
    live = api_key(client, org, scopes=ALL)
    client.get("/v1/knowledge/documents", headers=live)
    r = client.get("/v1/knowledge/documents", headers=live)
    b = err(r, 429, "monthly_quota_exceeded")
    assert b["error"]["retry_after"] > 0 and b["error"]["limit"] == 1


def test_search_outage(client, org, monkeypatch):  # noqa: F811
    async def down(*a, **kw):
        raise ConnectionError("vector store unreachable")
    monkeypatch.setattr(rag_service, "search_knowledge", down)
    key = api_key(client, org, scopes=ALL)
    b = err(client.post("/v1/knowledge/search", json={"query": "refund"}, headers=key), 503, "search_unavailable")
    assert "unreachable" not in str(b)            # internals are never returned


def test_portal_routes_keep_their_format(client, org):  # noqa: F811
    r = client.get("/tickets/TKT-NOPE", headers=org["h"])
    assert r.status_code == 404 and "error" not in r.json()
    r = client.post("/tickets", json={"title": ""}, headers=org["h"])
    assert r.status_code == 422 and "error" not in r.json()


def test_unexpected_failure_is_a_uniform_500_without_internals(client, org, monkeypatch):  # noqa: F811
    from app.services import ticket_service

    async def boom(*a, **kw):
        raise RuntimeError("db password=hunter2 leaked?")
    monkeypatch.setattr(ticket_service, "get_ticket", boom)
    key = api_key(client, org, scopes=ALL)
    b = err(client.get("/v1/tickets/TKT-1", headers=key), 500, "internal_error")
    assert "hunter2" not in str(b) and "request_id" in b["error"]["message"]


def test_success_responses_carry_the_request_id_too(client, org):  # noqa: F811
    key = api_key(client, org, scopes=ALL)
    r = client.get("/v1/knowledge/documents", headers=key)
    assert r.status_code == 200 and len(r.headers["X-Request-Id"]) == 32
    assert client.get("/health").headers.get("X-Request-Id")
