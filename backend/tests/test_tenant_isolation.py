"""Cross-tenant security tests — Organization A must never see Organization B.

Covers the two-company scenario:
  Alpha (Org A) with API key A, knowledge A, tickets A
  Beta   (Org B) with API key B, knowledge B, tickets B

Every path must deny cross-org access: portal JWT routes, external API-key
routes, knowledge search (RAG), and ticket reads.
"""
import pytest


def _signup(client, name: str, email: str):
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
    return {
        "org_id": data["organization_id"],
        "user_id": data["user_id"],
        "headers": {"Authorization": f"Bearer {data['access_token']}"},
    }


def _create_key(client, org, name, scopes):
    resp = client.post(
        "/api-keys",
        json={"name": name, "environment": "test", "scopes": scopes},
        headers=org["headers"],
    )
    assert resp.status_code == 201
    return resp.json()


# ══════════════════════════════════════════════════════════════════════════════
# Portal JWT isolation
# ══════════════════════════════════════════════════════════════════════════════


def test_beta_cannot_read_alpha_ticket(client):
    alpha, beta = _signup(client, "Alpha Co", "a@alpha.io"), _signup(client, "Beta Co", "b@beta.io")

    t = client.post(
        "/tickets",
        json={"title": "Alpha secret", "message": "Alpha internal detail"},
        headers=alpha["headers"],
    )
    assert t.status_code == 201
    tid = t.json()["id"]

    # Beta cannot fetch it
    assert client.get(f"/tickets/{tid}", headers=beta["headers"]).status_code == 404
    # Beta cannot list it
    listing = client.get("/tickets", headers=beta["headers"]).json()
    items = listing.get("items", listing) if isinstance(listing, dict) else listing
    assert all(item["id"] != tid for item in items)
    # Beta cannot update it
    assert client.patch(
        f"/tickets/{tid}",
        json={"status": "resolved"},
        headers=beta["headers"],
    ).status_code == 404


def test_beta_cannot_see_alpha_knowledge(client):
    alpha, beta = _signup(client, "Alpha Co 2", "a2@alpha.io"), _signup(client, "Beta Co 2", "b2@beta.io")

    up = client.post(
        "/knowledge/documents/upload",
        files={"file": ("alpha-secret.md", b"# Alpha internal\nDo not leak.", "text/markdown")},
        headers=alpha["headers"],
    )
    assert up.status_code == 201

    # Beta's document list is empty
    assert client.get("/knowledge/documents", headers=beta["headers"]).json() == []

    # Beta's knowledge search does not return Alpha chunks
    # (search hits the vector store; with Qdrant absent it may error or be
    # empty, but it must NEVER return Alpha content)
    resp = client.post("/knowledge/search", json={"query": "Alpha internal"}, headers=beta["headers"])
    assert resp.status_code in (200, 500)  # 500 only from missing vector store in tests
    if resp.status_code == 200:
        for r in resp.json().get("results", []):
            assert "Alpha" not in str(r.get("content", ""))


def test_beta_cannot_manage_alpha_team_or_keys(client):
    alpha, beta = _signup(client, "Alpha Co 3", "a3@alpha.io"), _signup(client, "Beta Co 3", "b3@beta.io")

    key = _create_key(client, alpha, "Alpha Key", ["tickets:read"])

    # Beta's key list does not include Alpha's key
    beta_keys = client.get("/api-keys", headers=beta["headers"]).json()
    assert all(k["id"] != key["id"] for k in beta_keys)

    # Beta cannot revoke or rotate Alpha's key
    assert client.delete(f"/api-keys/{key['id']}", headers=beta["headers"]).status_code == 404
    assert client.post(f"/api-keys/{key['id']}/rotate", headers=beta["headers"]).status_code == 404

    # Beta members list contains no Alpha users
    members = client.get("/invitations/members", headers=beta["headers"]).json()
    ids = [m.get("id") for m in members]
    assert alpha["user_id"] not in ids


# ══════════════════════════════════════════════════════════════════════════════
# External API (X-API-Key) isolation
# ══════════════════════════════════════════════════════════════════════════════


def test_api_key_a_cannot_read_key_b_tickets(client):
    alpha, beta = _signup(client, "Alpha Co 4", "a4@alpha.io"), _signup(client, "Beta Co 4", "b4@beta.io")

    key_a = _create_key(client, alpha, "Key A", ["tickets:read", "tickets:write"])
    key_b = _create_key(client, beta, "Key B", ["tickets:read", "tickets:write"])

    # Beta creates a ticket via its key
    t = client.post(
        "/v1/tickets",
        json={"title": "Beta ticket", "message": "Beta internal"},
        headers={"X-API-Key": key_b["key"]},
    )
    assert t.status_code == 201
    tid = t.json()["id"]

    # Alpha's key CANNOT read Beta's ticket
    resp = client.get(f"/v1/tickets/{tid}", headers={"X-API-Key": key_a["key"]})
    assert resp.status_code == 404

    # Beta's key CAN read its own ticket
    assert client.get(f"/v1/tickets/{tid}", headers={"X-API-Key": key_b["key"]}).status_code == 200


def test_api_key_scope_enforcement(client):
    alpha = _signup(client, "Alpha Co 5", "a5@alpha.io")
    read_only = _create_key(client, alpha, "Read Only", ["tickets:read"])

    # Write is denied with a read-only key
    resp = client.post(
        "/v1/tickets",
        json={"title": "Nope", "message": "Should fail"},
        headers={"X-API-Key": read_only["key"]},
    )
    assert resp.status_code == 403
    assert "scope" in resp.json()["detail"].lower()


def test_invalid_api_key_rejected(client):
    resp = client.get("/v1/tickets/TKT-X", headers={"X-API-Key": "relay_bogus_bogusbogus"})
    assert resp.status_code == 401

    resp = client.get("/v1/tickets/TKT-X")
    assert resp.status_code == 401


# ══════════════════════════════════════════════════════════════════════════════
# RAG tenant guard (unit level)
# ══════════════════════════════════════════════════════════════════════════════


@pytest.mark.asyncio
async def test_unscoped_rag_search_raises():
    """search_knowledge without organization_id must raise, never search all orgs."""
    from unittest.mock import MagicMock, patch

    from app.services.rag_service import search_knowledge

    mock_store = MagicMock()
    with patch("app.services.rag_service.get_vector_store", return_value=mock_store):
        with pytest.raises(ValueError):
            await search_knowledge(query="anything")
    mock_store.similarity_search_with_score.assert_not_called()


# ══════════════════════════════════════════════════════════════════════════════
# Upload security
# ══════════════════════════════════════════════════════════════════════════════


def test_upload_rejects_forged_pdf(client):
    alpha = _signup(client, "Alpha Co 6", "a6@alpha.io")

    # HTML pretending to be a PDF — magic bytes must reject it
    resp = client.post(
        "/knowledge/documents/upload",
        files={"file": ("evil.pdf", b"<html><script>alert(1)</script></html>", "application/pdf")},
        headers=alpha["headers"],
    )
    assert resp.status_code == 415


def test_upload_rejects_binary_as_text(client):
    alpha = _signup(client, "Alpha Co 7", "a7@alpha.io")

    resp = client.post(
        "/knowledge/documents/upload",
        files={"file": ("notes.txt", b"\x89PNG\r\n\x1a\n\x00\x00binary", "text/plain")},
        headers=alpha["headers"],
    )
    assert resp.status_code == 415


def test_upload_duplicate_content_rejected(client):
    alpha = _signup(client, "Alpha Co 8", "a8@alpha.io")
    content = b"# Unique doc\nAlpha proprietary content."

    first = client.post(
        "/knowledge/documents/upload",
        files={"file": ("doc1.md", content, "text/markdown")},
        headers=alpha["headers"],
    )
    assert first.status_code == 201

    second = client.post(
        "/knowledge/documents/upload",
        files={"file": ("doc2.md", content, "text/markdown")},
        headers=alpha["headers"],
    )
    assert second.status_code == 409
    assert second.json()["detail"]["code"] == "duplicate_document"


def test_duplicate_upload_across_orgs_allowed(client):
    """Same content in DIFFERENT orgs is fine — dedup is per-org, not global."""
    alpha, beta = _signup(client, "Alpha Co 9", "a9@alpha.io"), _signup(client, "Beta Co 9", "b9@beta.io")
    content = b"# Shared public knowledge\nBoth orgs can have this."

    assert client.post(
        "/knowledge/documents/upload",
        files={"file": ("doc.md", content, "text/markdown")},
        headers=alpha["headers"],
    ).status_code == 201
    assert client.post(
        "/knowledge/documents/upload",
        files={"file": ("doc.md", content, "text/markdown")},
        headers=beta["headers"],
    ).status_code == 201


# ══════════════════════════════════════════════════════════════════════════════
# Plan privilege escalation
# ══════════════════════════════════════════════════════════════════════════════


def test_customer_cannot_change_own_plan(client):
    alpha = _signup(client, "Alpha Co 10", "a10@alpha.io")

    # The 'plan' field no longer exists on the patch schema — plan is
    # platform-admin-only. Attempting it changes nothing.
    resp = client.patch("/settings/plan", json={"plan": "enterprise"}, headers=alpha["headers"])
    assert resp.status_code == 200  # patch succeeds (other fields)
    assert client.get("/settings/plan", headers=alpha["headers"]).json()["plan"] == "starter"
