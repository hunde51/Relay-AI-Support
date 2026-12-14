"""Phase 2 — API Key system tests."""
import asyncio
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.seed import DEFAULT_ORG_ID
from app.services.api_key_service import create_api_key, verify_api_key, revoke_api_key, rotate_api_key


# ── helpers ──────────────────────────────────────────────────────────────────

def _admin_headers(client: TestClient) -> dict:
    """Sign up an admin user (idempotent per test DB) and return JWT headers."""
    resp = client.post("/organizations", json={
        "org_name": "APIKey Org", "admin_email": "apikey-admin@test.com",
        "admin_name": "Admin", "password": "Password123!",
    })
    if resp.status_code == 201:
        token = resp.json()["access_token"]
    else:
        token = client.post("/auth/login", json={
            "email": "apikey-admin@test.com", "password": "Password123!"
        }).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


# ── unit: key generation & verification ──────────────────────────────────────

@pytest.mark.asyncio
async def test_create_and_verify_key(session_factory):
    async with session_factory() as db:
        key_orm, full_key = await create_api_key(db, DEFAULT_ORG_ID, "Test Key", scopes=["tickets:read"])
        assert full_key.startswith("relayai_live_")
        assert key_orm.is_active is True

        found = await verify_api_key(db, full_key)
        assert found is not None
        assert found.id == key_orm.id


@pytest.mark.asyncio
async def test_invalid_key_returns_none(session_factory):
    async with session_factory() as db:
        result = await verify_api_key(db, "relay_badprefix_invalidsecret")
        assert result is None


@pytest.mark.asyncio
async def test_revoke_key(session_factory):
    async with session_factory() as db:
        key_orm, full_key = await create_api_key(db, DEFAULT_ORG_ID, "Revoke Me", scopes=["tickets:read"])
        await revoke_api_key(db, key_orm.id, DEFAULT_ORG_ID)
        result = await verify_api_key(db, full_key)
        assert result is None


@pytest.mark.asyncio
async def test_rotate_key(session_factory):
    async with session_factory() as db:
        old_orm, old_key = await create_api_key(db, DEFAULT_ORG_ID, "Rotate Me", scopes=["tickets:read"])
        result = await rotate_api_key(db, old_orm.id, DEFAULT_ORG_ID)
        assert result is not None
        new_orm, new_key = result

        # production rotation: the old key keeps working during the grace
        # period (at most 24 h, see test_api_keys.py for the cut-off)
        assert await verify_api_key(db, old_key) is not None
        # new key works
        assert await verify_api_key(db, new_key) is not None
        assert new_orm.name == old_orm.name


# ── API endpoints ─────────────────────────────────────────────────────────────

def test_create_key_endpoint(client: TestClient):
    headers = _admin_headers(client)
    resp = client.post("/api-keys", json={"name": "Production", "scopes": ["tickets:read", "tickets:write"]}, headers=headers)
    assert resp.status_code == 201
    data = resp.json()
    assert "key" in data          # shown once
    assert data["key"].startswith("relayai_live_")
    assert data["name"] == "Production"
    assert data["is_active"] is True


def test_list_keys_endpoint(client: TestClient):
    headers = _admin_headers(client)
    client.post("/api-keys", json={"name": "Key A", "scopes": ["tickets:read", "tickets:write"]}, headers=headers)
    client.post("/api-keys", json={"name": "Key B", "scopes": ["tickets:read", "tickets:write"]}, headers=headers)
    resp = client.get("/api-keys", headers=headers)
    assert resp.status_code == 200
    names = [k["name"] for k in resp.json()]
    assert "Key A" in names
    assert "Key B" in names


def test_revoke_key_endpoint(client: TestClient):
    headers = _admin_headers(client)
    create_resp = client.post("/api-keys", json={"name": "To Revoke", "scopes": ["tickets:read", "tickets:write"]}, headers=headers)
    key_id = create_resp.json()["id"]
    resp = client.delete(f"/api-keys/{key_id}", headers=headers)
    assert resp.status_code == 204


def test_rotate_key_endpoint(client: TestClient):
    headers = _admin_headers(client)
    create_resp = client.post("/api-keys", json={"name": "To Rotate", "scopes": ["tickets:read", "tickets:write"]}, headers=headers)
    key_id = create_resp.json()["id"]
    resp = client.post(f"/api-keys/{key_id}/rotate", headers=headers)
    assert resp.status_code == 201
    data = resp.json()
    assert "key" in data
    assert data["key"].startswith("relayai_live_")


def test_viewer_role_cannot_create_key(client: TestClient, session_factory):
    async def _seed_agent():
        from app.db.models import OrganizationORM, UserORM
        async with session_factory() as db:
            db.add(OrganizationORM(id=DEFAULT_ORG_ID, name="Default", slug="default"))
            await db.flush()
            db.add(UserORM(id="USR-AGENT", organization_id=DEFAULT_ORG_ID, name="Agent", email="agent@test.com", role="viewer"))
            await db.commit()
    asyncio.run(_seed_agent())
    resp = client.post("/auth/token", json={
        "user_id": "USR-AGENT", "organization_id": DEFAULT_ORG_ID, "role": "viewer"
    })
    headers = {"Authorization": f"Bearer {resp.json()['access_token']}"}
    resp = client.post("/api-keys", json={"name": "Forbidden", "scopes": ["tickets:read", "tickets:write"]}, headers=headers)
    assert resp.status_code == 403


# ── external /v1/tickets endpoint ─────────────────────────────────────────────

def test_external_create_ticket_with_api_key(client: TestClient):
    # create a key via the admin endpoint first
    admin_headers = _admin_headers(client)
    key_resp = client.post("/api-keys", json={"name": "External", "scopes": ["tickets:read", "tickets:write"]}, headers=admin_headers)
    full_key = key_resp.json()["key"]

    resp = client.post(
        "/v1/tickets",
        json={"title": "Charged twice", "message": "I was billed twice in June."},
        headers={"X-API-Key": full_key},
    )
    assert resp.status_code == 201
    data = resp.json()
    assert data["title"] == "Charged twice"
    assert data["source"] == "api"
    assert data["organization_id"] is not None


def test_external_get_ticket_with_api_key(client: TestClient):
    admin_headers = _admin_headers(client)
    key_resp = client.post("/api-keys", json={"name": "Read Key", "scopes": ["tickets:read", "tickets:write"]}, headers=admin_headers)
    full_key = key_resp.json()["key"]

    create = client.post(
        "/v1/tickets",
        json={"title": "Test", "message": "Test message"},
        headers={"X-API-Key": full_key},
    )
    ticket_id = create.json()["id"]

    get = client.get(f"/v1/tickets/{ticket_id}", headers={"X-API-Key": full_key})
    assert get.status_code == 200
    assert get.json()["id"] == ticket_id


def test_external_invalid_key_rejected(client: TestClient):
    resp = client.post(
        "/v1/tickets",
        json={"title": "Test", "message": "Test"},
        headers={"X-API-Key": "relay_badkey_invalid"},
    )
    assert resp.status_code == 401


def test_external_no_key_rejected(client: TestClient):
    resp = client.post("/v1/tickets", json={"title": "Test", "message": "Test"})
    assert resp.status_code == 401
