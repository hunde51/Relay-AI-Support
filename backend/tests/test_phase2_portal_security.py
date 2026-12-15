"""Phase 2 — Developer portal security, tenant isolation, API request logs, and knowledge durability tests."""
import asyncio
from datetime import timedelta
from unittest.mock import AsyncMock, patch

import pytest

from app.core.api_key_rate_limit import get_api_key_rate_limiter
from app.models.base import utc_now
from app.services.api_key_service import create_api_key


def _signup_org(client, name: str, email: str):
    resp = client.post(
        "/organizations",
        json={
            "org_name": name,
            "admin_email": email,
            "admin_name": f"{name} Owner",
            "password": "StrongPassword1!",
        },
    )
    assert resp.status_code == 201
    data = resp.json()
    return data["organization_id"], data["user_id"], {"Authorization": f"Bearer {data['access_token']}"}


def test_anonymous_portal_requests_rejected(client):
    protected_gets = [
        "/dashboard/summary",
        "/dashboard/developer-overview",
        "/api-keys",
        "/knowledge/sources",
        "/knowledge/documents",
        "/usage/summary",
        "/usage/requests",
        "/usage/requests/summary",
        "/settings/workspace",
        "/settings/plan",
        "/webhooks/endpoints",
        "/invitations",
        "/invitations/members",
        "/tickets",
        "/customers",
        "/analytics/categories",
    ]
    for path in protected_gets:
        resp = client.get(path)
        assert resp.status_code == 401, f"{path} unexpectedly returned {resp.status_code}"

    assert client.post("/knowledge/search", json={"query": "billing"}).status_code == 401
    assert client.post("/api-keys", json={"name": "Anon", "scopes": ["tickets:read", "tickets:write"]}).status_code == 401


def test_forged_jwt_without_persisted_membership_rejected(client):
    import jwt as pyjwt

    # Mint a token directly with the app's secret — no dev endpoint needed.
    from app.core.config import settings
    tok = pyjwt.encode(
        {"sub": "USR-GHOST", "org": "ORG-GHOST", "role": "admin"},
        settings.JWT_SECRET,
        algorithm="HS256",
    )
    resp = client.get("/dashboard/developer-overview", headers={"Authorization": f"Bearer {tok}"})
    assert resp.status_code == 401


def test_cross_company_isolation_keys_knowledge_and_logs(client, session_factory):
    org_a, _, headers_a = _signup_org(client, "Alpha Co", "alpha@alpha.io")
    org_b, _, headers_b = _signup_org(client, "Beta Co", "beta@beta.io")

    # Alpha creates an API key and a knowledge doc
    key_a = client.post(
        "/api-keys",
        json={"name": "Alpha Prod", "environment": "production", "scopes": ["tickets:read", "tickets:write", "knowledge:read"]},
        headers=headers_a,
    )
    assert key_a.status_code == 201
    key_a_id = key_a.json()["id"]
    key_a_secret = key_a.json()["key"]

    # List keys never exposes full secret
    list_a = client.get("/api-keys", headers=headers_a).json()
    assert len(list_a) == 1
    assert "key" not in list_a[0]
    assert list_a[0]["environment"] == "production"

    # Beta cannot see, rotate, or revoke Alpha's key
    assert client.get("/api-keys", headers=headers_b).json() == []
    assert client.post(f"/api-keys/{key_a_id}/rotate", headers=headers_b).status_code == 404
    assert client.delete(f"/api-keys/{key_a_id}", headers=headers_b).status_code == 404

    # Alpha uploads a knowledge document
    up_a = client.post(
        "/knowledge/documents/upload",
        files={"file": ("alpha-guide.md", b"# Alpha Guide\nUse Alpha API.", "text/markdown")},
        headers=headers_a,
    )
    assert up_a.status_code == 201
    doc_a_id = up_a.json()["id"]

    # Beta cannot see, get, ingest, list chunks/jobs, or delete Alpha's doc
    assert client.get("/knowledge/documents", headers=headers_b).json() == []
    assert client.get(f"/knowledge/documents/{doc_a_id}", headers=headers_b).status_code == 404
    assert client.post(f"/knowledge/documents/{doc_a_id}/ingest", headers=headers_b).status_code == 404
    assert client.get(f"/knowledge/documents/{doc_a_id}/chunks", headers=headers_b).status_code == 404
    assert client.get(f"/knowledge/documents/{doc_a_id}/jobs", headers=headers_b).status_code == 404
    assert client.delete(f"/knowledge/documents/{doc_a_id}", headers=headers_b).status_code == 404

    # Alpha calls /v1/tickets with X-API-Key
    t_resp = client.post(
        "/v1/tickets",
        json={"title": "API Ticket", "message": "Help from backend"},
        headers={"X-API-Key": key_a_secret},
    )
    assert t_resp.status_code == 201
    assert t_resp.json()["organization_id"] == org_a

    # Alpha sees request log; Beta does not
    logs_a = client.get("/usage/requests", headers=headers_a).json()
    assert logs_a["total"] == 1
    assert logs_a["items"][0]["path"] == "/v1/tickets"
    assert logs_a["items"][0]["status_code"] == 201
    assert logs_a["items"][0]["api_key_id"] == key_a_id
    assert logs_a["items"][0]["environment"] == "production"

    logs_b = client.get("/usage/requests", headers=headers_b).json()
    assert logs_b["total"] == 0


def test_role_permissions_for_developer_and_viewer(client, session_factory):
    org_id, _, admin_headers = _signup_org(client, "Role Co", "owner@roleco.io")

    # Create a developer and a viewer user in Role Co
    async def _seed_roles():
        from app.db.models import UserORM
        async with session_factory() as db:
            db.add(UserORM(id="USR-DEV1", organization_id=org_id, name="Dev", email="dev@roleco.io", role="developer"))
            db.add(UserORM(id="USR-VIEW1", organization_id=org_id, name="Viewer", email="view@roleco.io", role="viewer"))
            await db.commit()

    asyncio.run(_seed_roles())

    dev_tok = client.post("/auth/token", json={"user_id": "USR-DEV1", "organization_id": org_id, "role": "developer"}).json()["access_token"]
    view_tok = client.post("/auth/token", json={"user_id": "USR-VIEW1", "organization_id": org_id, "role": "viewer"}).json()["access_token"]
    dev_h = {"Authorization": f"Bearer {dev_tok}"}
    view_h = {"Authorization": f"Bearer {view_tok}"}

    # Viewer can read portal data but cannot mutate keys, knowledge, or settings
    assert client.get("/api-keys", headers=view_h).status_code == 200
    # Doc 16: usage counts are for every role; request logs and costs are admin-only.
    assert client.get("/usage/summary", headers=view_h).status_code == 200
    assert client.get("/usage/requests", headers=view_h).status_code == 403
    assert client.post("/api-keys", json={"name": "Nope", "scopes": ["tickets:read", "tickets:write"]}, headers=view_h).status_code == 403
    assert client.post("/knowledge/sources", json={"name": "Nope"}, headers=view_h).status_code == 403

    # Developer can manage API keys, knowledge and webhooks (Step 5 spec:
    # "configure permitted webhooks"), but cannot change the company plan.
    dev_key = client.post("/api-keys", json={"name": "Dev Key", "environment": "test", "expires_in_days": 30, "scopes": ["tickets:read", "tickets:write"]}, headers=dev_h)
    assert dev_key.status_code == 201
    assert dev_key.json()["environment"] == "test"
    assert dev_key.json()["expires_at"] is not None

    assert client.patch("/settings/plan", json={"plan": "pro"}, headers=dev_h).status_code == 403
    assert client.post("/webhooks/endpoints", json={"url": "https://x.io/hook", "events": ["ticket.created"]}, headers=dev_h).status_code == 201
    assert client.post("/webhooks/endpoints", json={"url": "https://x.io/hook2", "events": ["ticket.created"]}, headers=view_h).status_code == 403


def test_v1_knowledge_search_and_scopes(client):
    org_id, _, headers = _signup_org(client, "KB API Co", "kb@kbapi.io")

    # Key without knowledge:read should get 403
    no_kb = client.post(
        "/api-keys",
        json={"name": "Tickets Only", "scopes": ["tickets:read"]},
        headers=headers,
    ).json()["key"]
    assert client.post("/v1/knowledge/search", json={"query": "refund"}, headers={"X-API-Key": no_kb}).status_code == 403

    # Key with knowledge:read succeeds and scopes search to org_id
    with_kb = client.post(
        "/api-keys",
        json={"name": "KB Reader", "scopes": ["knowledge:read"]},
        headers=headers,
    ).json()["key"]

    with patch("app.services.rag_service.search_knowledge", new_callable=AsyncMock) as mock_search:
        mock_search.return_value = [
            {"chunk_id": "DOC-1-0", "document_id": "DOC-1", "source": "Policy", "content": "30 day refund", "score": 0.91}
        ]
        resp = client.post(
            "/v1/knowledge/search",
            json={"query": "refund policy", "top_k": 3},
            headers={"X-API-Key": with_kb},
        )
        assert resp.status_code == 200
        assert resp.json()["results"][0]["chunk_id"] == "DOC-1-0"
        mock_search.assert_awaited_once()
        args, kwargs = mock_search.call_args
        assert args == ("refund policy",)
        assert kwargs["top_k"] == 3 and kwargs["organization_id"] == org_id
        assert kwargs["environment"] == "production" and kwargs["source_id"] is None


def test_v1_api_key_rate_limit_enforced_and_logged(client):
    org_id, _, headers = _signup_org(client, "Rate Co", "rate@rateco.io")
    get_api_key_rate_limiter().clear_local_state()

    assert client.patch("/settings/plan", json={"api_rate_limit": 2}, headers=headers).status_code == 200
    full_key = client.post("/api-keys", json={"name": "Limited", "scopes": ["tickets:write"]}, headers=headers).json()["key"]

    for _ in range(2):
        r = client.post("/v1/tickets", json={"title": "OK", "message": "msg"}, headers={"X-API-Key": full_key})
        assert r.status_code == 201

    r3 = client.post("/v1/tickets", json={"title": "Blocked", "message": "msg"}, headers={"X-API-Key": full_key})
    assert r3.status_code == 429

    summary = client.get("/usage/requests/summary", headers=headers).json()
    assert summary["total_requests"] == 3
    assert summary["error_4xx"] == 1


def test_expired_api_key_rejected(client, session_factory):
    org_id, user_id, _ = _signup_org(client, "Exp Co", "exp@expco.io")

    async def _make_expired():
        async with session_factory() as db:
            key, full_key = await create_api_key(
                db,
                org_id,
                "Expired Key",
                scopes=["tickets:read"],
                created_by_user_id=user_id,
            )
            # Creation refuses past expiries; simulate the clock passing it.
            key.expires_at = utc_now() - timedelta(minutes=5)
            await db.commit()
            return full_key

    expired_key = asyncio.run(_make_expired())
    resp = client.get("/v1/tickets/TKT-NONE", headers={"X-API-Key": expired_key})
    assert resp.status_code == 401


def test_knowledge_upload_validation_and_delete(client, session_factory):
    org_id, _, headers = _signup_org(client, "KB Clean Co", "clean@kb.io")

    bad_type = client.post(
        "/knowledge/documents/upload",
        files={"file": ("malware.exe", b"mz", "application/octet-stream")},
        headers=headers,
    )
    assert bad_type.status_code == 415

    empty = client.post(
        "/knowledge/documents/upload",
        files={"file": ("empty.txt", b"", "text/plain")},
        headers=headers,
    )
    assert empty.status_code == 400

    up = client.post(
        "/knowledge/documents/upload",
        files={"file": ("notes.txt", b"hello knowledge", "text/plain")},
        headers=headers,
    )
    assert up.status_code == 201
    doc_id = up.json()["id"]

    with patch("app.services.rag_service.delete_vectors") as mock_del:
        del_resp = client.delete(f"/knowledge/documents/{doc_id}", headers=headers)
        assert del_resp.status_code == 204
        mock_del.assert_called_once()
        # The vector delete is always scoped to the document's organization.
        assert mock_del.call_args.args[0] == org_id and mock_del.call_args.kwargs == {"document_id": doc_id}
