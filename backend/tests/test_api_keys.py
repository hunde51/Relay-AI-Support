"""API key management, authentication & security (doc 12).

Exercises the real HTTP API (portal + /v1) plus a real in-memory Qdrant for
vector isolation. Groups follow spec §12: scopes, environments, lifetimes,
limits, rotation, rate limits & usage, secret handling.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from datetime import timedelta
from unittest.mock import patch

import pytest
from sqlalchemy import select

from app.core.api_scopes import GRANTABLE_SCOPES, RESERVED_SCOPES
from app.core.config import settings
from app.db.models import ApiKeyORM, AuditLogORM, utc_now
from app.main import app

PW = "Password123!"
RW = ["tickets:read", "tickets:write"]


# ── helpers ──────────────────────────────────────────────────────────────────

def H(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def K(key: str) -> dict:
    return {"X-API-Key": key}


def code(resp) -> str | None:
    d = resp.json().get("detail")
    return d.get("code") if isinstance(d, dict) else None


def signup(client, name: str, email: str) -> dict:
    r = client.post("/organizations", json={
        "org_name": name, "admin_email": email, "admin_name": "Owner", "password": PW,
    })
    assert r.status_code == 201, r.text
    body = r.json()
    body["h"] = H(body["access_token"])
    return body


@pytest.fixture()
def org(client):
    return signup(client, "Keys Co", "owner@keys.example.com")


def make_key(client, org, *, env="production", scopes=RW, name="k", **extra):
    r = client.post("/api-keys", json={"name": name, "environment": env, "scopes": scopes, **extra},
                    headers=org["h"])
    assert r.status_code == 201, r.text
    return r.json()


def run(coro):
    return asyncio.run(coro)


def db_update(session_factory, model, row_id, **values):
    async def _u():
        async with session_factory() as db:
            row = await db.get(model, row_id)
            for k, v in values.items():
                setattr(row, k, v)
            await db.commit()
    run(_u())


def db_get(session_factory, model, row_id):
    async def _g():
        async with session_factory() as db:
            return await db.get(model, row_id)
    return run(_g())


def new_ticket(client, key: str, title="t") -> dict:
    r = client.post("/v1/tickets", json={"title": title, "message": "m"}, headers=K(key))
    assert r.status_code == 201, r.text
    return r.json()


# ══════════════════════════════════════════════════════════════════════════════
# Scopes
# ══════════════════════════════════════════════════════════════════════════════

def test_read_and_write_scopes_permit_their_operations(client, org):
    writer = make_key(client, org, scopes=["tickets:write"])["key"]
    reader = make_key(client, org, scopes=["tickets:read"], name="r")["key"]
    t = new_ticket(client, writer)
    assert client.get(f"/v1/tickets/{t['id']}", headers=K(reader)).status_code == 200


def test_missing_scope_returns_403(client, org):
    writer = make_key(client, org, scopes=["tickets:write"])["key"]
    reader = make_key(client, org, scopes=["tickets:read"], name="r")["key"]
    t = new_ticket(client, writer)
    r = client.get(f"/v1/tickets/{t['id']}", headers=K(writer))
    assert r.status_code == 403 and r.json()["detail"] == "tickets:read scope required"
    assert client.post("/v1/tickets", json={"title": "x", "message": "y"}, headers=K(reader)).status_code == 403
    assert client.get("/v1/knowledge/documents", headers=K(reader)).status_code == 403
    assert client.post("/v1/knowledge/search", json={"query": "q"}, headers=K(reader)).status_code == 403


def test_empty_or_missing_scopes_rejected_at_creation(client, org):
    for body in ({"name": "a"}, {"name": "b", "scopes": []}, {"name": "c", "scopes": ["  "]}):
        r = client.post("/api-keys", json=body, headers=org["h"])
        assert r.status_code == 422 and code(r) == "scopes_required", r.text


def test_empty_scope_list_grants_nothing(client, org, session_factory):
    """A (legacy) key stored with no scopes cannot call any /v1 route."""
    key = make_key(client, org, scopes=["tickets:read"])
    db_update(session_factory, ApiKeyORM, key["id"], scopes=[])
    k = K(key["key"])
    assert client.post("/v1/tickets", json={"title": "x", "message": "y"}, headers=k).status_code == 403
    assert client.get("/v1/tickets/TKT-1", headers=k).status_code == 403
    assert client.get("/v1/knowledge/documents", headers=k).status_code == 403
    assert client.post("/v1/knowledge/search", json={"query": "q"}, headers=k).status_code == 403


def test_unknown_and_reserved_scopes_rejected(client, org):
    r = client.post("/api-keys", json={"name": "x", "scopes": ["tickets:read", "admin:*"]}, headers=org["h"])
    assert r.status_code == 422 and code(r) == "invalid_scope"
    for scope in sorted(RESERVED_SCOPES):
        r = client.post("/api-keys", json={"name": "x", "scopes": [scope]}, headers=org["h"])
        assert r.status_code == 422 and code(r) == "scope_not_available", scope
    assert GRANTABLE_SCOPES == {"tickets:read", "tickets:write", "knowledge:read"}


def _required_scopes(dependant) -> set:
    found = set()
    for dep in dependant.dependencies:
        scope = getattr(dep.call, "required_scope", None)
        if scope is not None:
            found.add(scope.value)
        found |= _required_scopes(dep)
    return found


def _api_routes(routes):
    for r in routes:
        inner = getattr(r, "original_router", None)
        if inner is not None:
            yield from _api_routes(inner.routes)
        elif hasattr(r, "dependant"):
            yield r


def test_every_v1_route_declares_exactly_one_grantable_scope():
    v1 = [r for r in _api_routes(app.routes) if r.path.startswith("/v1")]
    assert len(v1) >= 4
    used = set()
    for route in v1:
        scopes = _required_scopes(route.dependant)
        assert len(scopes) == 1, f"{route.path} declares {scopes}"
        assert scopes <= GRANTABLE_SCOPES
        used |= scopes
    # every grantable scope is actually used by some route, and nothing else is grantable
    assert used == GRANTABLE_SCOPES


def test_key_is_never_read_from_query_string(client, org):
    key = make_key(client, org)["key"]
    assert client.get(f"/v1/tickets/TKT-1?api_key={key}").status_code == 401
    assert client.get(f"/v1/tickets/TKT-1?x-api-key={key}").status_code == 401


# ══════════════════════════════════════════════════════════════════════════════
# Environments
# ══════════════════════════════════════════════════════════════════════════════

def test_ticket_environment_isolation(client, org):
    test_key = make_key(client, org, env="test")["key"]
    live_key = make_key(client, org, env="production", name="live")["key"]
    assert test_key.startswith("relayai_test_") and live_key.startswith("relayai_live_")

    t_test = new_ticket(client, test_key, "test ticket")
    t_live = new_ticket(client, live_key, "live ticket")
    t_portal = client.post("/tickets", json={"title": "portal", "message": "m"}, headers=org["h"]).json()
    assert t_test["environment"] == "test" and t_live["environment"] == "production"
    assert t_portal["environment"] == "production"

    assert client.get(f"/v1/tickets/{t_test['id']}", headers=K(test_key)).status_code == 200
    assert client.get(f"/v1/tickets/{t_live['id']}", headers=K(live_key)).status_code == 200
    assert client.get(f"/v1/tickets/{t_portal['id']}", headers=K(live_key)).status_code == 200
    # same organization, other environment: invisible
    assert client.get(f"/v1/tickets/{t_live['id']}", headers=K(test_key)).status_code == 404
    assert client.get(f"/v1/tickets/{t_portal['id']}", headers=K(test_key)).status_code == 404
    assert client.get(f"/v1/tickets/{t_test['id']}", headers=K(live_key)).status_code == 404

    # portal members see both, and can filter
    all_ids = {t["id"] for t in client.get("/tickets", headers=org["h"]).json()["items"]}
    assert {t_test["id"], t_live["id"]} <= all_ids
    only_test = client.get("/tickets?environment=test", headers=org["h"]).json()["items"]
    assert [t["id"] for t in only_test] == [t_test["id"]]


def test_knowledge_document_environment_isolation(client, org):
    def upload(env, name):
        r = client.post(f"/knowledge/documents/upload?environment={env}",
                        files={"file": (name, b"same content in both environments", "text/plain")},
                        headers=org["h"])
        assert r.status_code == 201, r.text
        return r.json()

    live_doc = upload("production", "live.txt")
    test_doc = upload("test", "test.txt")  # identical bytes allowed in the other environment
    assert test_doc["environment"] == "test"

    test_key = make_key(client, org, env="test", scopes=["knowledge:read"])["key"]
    live_key = make_key(client, org, scopes=["knowledge:read"], name="live")["key"]
    seen_test = {d["id"] for d in client.get("/v1/knowledge/documents", headers=K(test_key)).json()}
    seen_live = {d["id"] for d in client.get("/v1/knowledge/documents", headers=K(live_key)).json()}
    assert seen_test == {test_doc["id"]}
    assert seen_live == {live_doc["id"]}


@pytest.fixture()
def real_qdrant():
    """A real in-memory Qdrant + langchain store with deterministic embeddings."""
    from langchain_core.documents import Document
    from langchain_core.embeddings import DeterministicFakeEmbedding
    from langchain_qdrant import QdrantVectorStore
    from qdrant_client import QdrantClient
    from qdrant_client.models import Distance, VectorParams

    qc = QdrantClient(location=":memory:")
    qc.create_collection("kb", vectors_config=VectorParams(size=16, distance=Distance.COSINE))
    store = QdrantVectorStore(client=qc, collection_name="kb", embedding=DeterministicFakeEmbedding(size=16))

    def add(text, **meta):
        store.add_documents([Document(page_content=text, metadata=meta)])

    with patch("app.services.rag_service.get_vector_store", return_value=store):
        yield add


def test_vector_search_isolates_organization_and_environment(real_qdrant):
    from app.services.rag_service import search_knowledge

    q = "how do refunds work"
    real_qdrant(q, organization_id="ORG-A", environment="production", chunk_id="a-live")
    real_qdrant(q, organization_id="ORG-A", environment="test", chunk_id="a-test")
    real_qdrant(q, organization_id="ORG-A", chunk_id="a-legacy")  # written before environments
    real_qdrant(q, organization_id="ORG-B", environment="production", chunk_id="b-live")
    real_qdrant(q, organization_id="ORG-B", environment="test", chunk_id="b-test")

    live = run(search_knowledge(q, top_k=10, organization_id="ORG-A", environment="production"))
    test = run(search_knowledge(q, top_k=10, organization_id="ORG-A", environment="test"))
    assert {r["chunk_id"] for r in live} == {"a-live", "a-legacy"}
    assert {r["chunk_id"] for r in test} == {"a-test"}


def test_v1_knowledge_search_uses_key_environment(client, org, real_qdrant):
    q = "reset my password"
    real_qdrant(q, organization_id=org["organization_id"], environment="production", chunk_id="live")
    real_qdrant(q, organization_id=org["organization_id"], environment="test", chunk_id="test")
    real_qdrant(q, organization_id="ORG-OTHER", environment="test", chunk_id="other")

    for env, expected in (("test", {"test"}), ("production", {"live"})):
        key = make_key(client, org, env=env, scopes=["knowledge:read"], name=env)["key"]
        r = client.post("/v1/knowledge/search", json={"query": q, "top_k": 10}, headers=K(key))
        assert r.status_code == 200
        assert {x["chunk_id"] for x in r.json()["results"]} == expected


def test_document_vector_delete_targets_payload_fields(real_qdrant):
    """Regression: deletes used bare keys and removed nothing."""
    from app.services import rag_service

    real_qdrant("doc text", organization_id="ORG-A", document_id="DOC-1", chunk_id="c1")
    store = rag_service.get_vector_store()
    with patch("app.services.rag_service.get_qdrant_client", return_value=store.client), \
         patch("app.services.rag_service.COLLECTION_NAME", "kb"):
        run(rag_service.delete_document_vectors("DOC-1", "ORG-A"))
    assert run(rag_service.search_knowledge("doc text", organization_id="ORG-A")) == []


# ══════════════════════════════════════════════════════════════════════════════
# Lifetimes
# ══════════════════════════════════════════════════════════════════════════════

def _days_until(iso: str) -> float:
    from datetime import datetime
    return (datetime.fromisoformat(iso) - utc_now()).total_seconds() / 86400


def test_default_and_maximum_lifetimes(client, org):
    assert 29.9 < _days_until(make_key(client, org, env="test")["expires_at"]) <= 30
    assert 89.9 < _days_until(make_key(client, org, name="p")["expires_at"]) <= 90
    assert 364.9 < _days_until(make_key(client, org, name="p2", expires_in_days=365)["expires_at"]) <= 365
    for env, days in (("test", 91), ("production", 366)):
        r = client.post("/api-keys", json={"name": "x", "environment": env, "scopes": RW, "expires_in_days": days},
                        headers=org["h"])
        assert r.status_code == 422 and code(r) == "invalid_expiration"


def test_expired_key_rejected_and_shown_expired(client, org, session_factory):
    key = make_key(client, org)
    db_update(session_factory, ApiKeyORM, key["id"], expires_at=utc_now() - timedelta(seconds=1))
    assert client.get("/v1/tickets/TKT-1", headers=K(key["key"])).status_code == 401
    shown = client.get(f"/api-keys/{key['id']}", headers=org["h"]).json()
    assert shown["status"] == "expired" and shown["is_active"] is False


# ══════════════════════════════════════════════════════════════════════════════
# Active-key limits
# ══════════════════════════════════════════════════════════════════════════════

def test_active_key_limit_per_environment(client, org, session_factory, monkeypatch):
    monkeypatch.setattr(settings, "API_KEY_MAX_ACTIVE_TEST", 3)
    keys = [make_key(client, org, env="test", name=f"t{i}") for i in range(3)]
    r = client.post("/api-keys", json={"name": "t4", "environment": "test", "scopes": RW}, headers=org["h"])
    assert r.status_code == 409 and code(r) == "api_key_limit_reached"
    # production has its own allowance
    make_key(client, org, env="production", name="p")

    # revoked keys do not count
    assert client.delete(f"/api-keys/{keys[0]['id']}", headers=org["h"]).status_code == 204
    make_key(client, org, env="test", name="t5")
    # expired keys do not count
    db_update(session_factory, ApiKeyORM, keys[1]["id"], expires_at=utc_now() - timedelta(seconds=1))
    make_key(client, org, env="test", name="t6")
    r = client.post("/api-keys", json={"name": "t7", "environment": "test", "scopes": RW}, headers=org["h"])
    assert r.status_code == 409


def test_rotation_pending_keys_count_as_active(client, org, monkeypatch):
    monkeypatch.setattr(settings, "API_KEY_MAX_ACTIVE_PRODUCTION", 2)
    k1 = make_key(client, org, name="a")
    assert client.post(f"/api-keys/{k1['id']}/rotate", headers=org["h"]).status_code == 201
    # old (rotation_pending) + new = 2 active → cap reached
    r = client.post("/api-keys", json={"name": "b", "scopes": RW}, headers=org["h"])
    assert r.status_code == 409


# ══════════════════════════════════════════════════════════════════════════════
# Status & rotation
# ══════════════════════════════════════════════════════════════════════════════

def test_production_rotation_overlap_then_cutoff(client, org, session_factory):
    old = make_key(client, org)
    r = client.post(f"/api-keys/{old['id']}/rotate", headers=org["h"])
    assert r.status_code == 201
    new = r.json()
    assert new["key"].startswith("relayai_live_") and new["key"] != old["key"]
    assert new["scopes"] == old["scopes"] and new["environment"] == "production"
    assert new["rotated_from_key_id"] == old["id"]
    prev = new["previous_key"]
    assert prev["status"] == "rotation_pending" and prev["replaced_by_key_id"] == new["id"]
    assert 23.9 < _days_until(prev["rotation_deadline"]) * 24 <= 24

    # both work during the overlap
    assert client.get("/v1/tickets/TKT-1", headers=K(old["key"])).status_code == 404
    assert client.get("/v1/tickets/TKT-1", headers=K(new["key"])).status_code == 404

    # grace period over: rejected by authentication itself (no job needed)
    db_update(session_factory, ApiKeyORM, old["id"], rotation_deadline=utc_now() - timedelta(seconds=1))
    assert client.get("/v1/tickets/TKT-1", headers=K(old["key"])).status_code == 401
    assert client.get(f"/api-keys/{old['id']}", headers=org["h"]).json()["status"] == "rotated"
    assert client.get("/v1/tickets/TKT-1", headers=K(new["key"])).status_code == 404


def test_rotation_deadline_never_exceeds_original_expiry(client, org, session_factory):
    old = make_key(client, org)
    db_update(session_factory, ApiKeyORM, old["id"], expires_at=utc_now() + timedelta(hours=2))
    prev = client.post(f"/api-keys/{old['id']}/rotate", headers=org["h"]).json()["previous_key"]
    assert _days_until(prev["rotation_deadline"]) * 24 <= 2.01
    db_update(session_factory, ApiKeyORM, old["id"], expires_at=utc_now() - timedelta(seconds=1))
    assert client.get("/v1/tickets/TKT-1", headers=K(old["key"])).status_code == 401


def test_test_key_rotation_replaces_immediately(client, org):
    old = make_key(client, org, env="test")
    new = client.post(f"/api-keys/{old['id']}/rotate", headers=org["h"]).json()
    assert new["key"].startswith("relayai_test_")
    assert new["previous_key"]["status"] == "rotated"
    assert client.get("/v1/tickets/TKT-1", headers=K(old["key"])).status_code == 401
    assert client.get("/v1/tickets/TKT-1", headers=K(new["key"])).status_code == 404


def test_only_active_keys_can_be_rotated(client, org, session_factory):
    expired = make_key(client, org, name="e")
    db_update(session_factory, ApiKeyORM, expired["id"], expires_at=utc_now() - timedelta(seconds=1))
    revoked = make_key(client, org, name="r")
    client.delete(f"/api-keys/{revoked['id']}", headers=org["h"])
    pending = make_key(client, org, name="p")
    client.post(f"/api-keys/{pending['id']}/rotate", headers=org["h"])
    for k in (expired, revoked, pending):
        r = client.post(f"/api-keys/{k['id']}/rotate", headers=org["h"])
        assert r.status_code == 409 and code(r) == "api_key_not_rotatable", k["name"]


def test_revoke_ends_rotation_grace_and_never_reactivates(client, org):
    old = make_key(client, org)
    client.post(f"/api-keys/{old['id']}/rotate", headers=org["h"])
    assert client.delete(f"/api-keys/{old['id']}", headers=org["h"]).status_code == 204
    assert client.get("/v1/tickets/TKT-1", headers=K(old["key"])).status_code == 401
    assert client.get(f"/api-keys/{old['id']}", headers=org["h"]).json()["status"] == "revoked"
    # revoking again is idempotent and keeps it revoked
    assert client.delete(f"/api-keys/{old['id']}", headers=org["h"]).status_code == 204
    assert client.post(f"/api-keys/{old['id']}/rotate", headers=org["h"]).status_code == 409


def test_rotation_and_revocation_are_audited_without_secrets(client, org, session_factory):
    old = make_key(client, org)
    new = client.post(f"/api-keys/{old['id']}/rotate", headers=org["h"]).json()
    client.delete(f"/api-keys/{new['id']}", headers=org["h"])

    async def _rows():
        async with session_factory() as db:
            return (await db.execute(select(AuditLogORM).where(
                AuditLogORM.organization_id == org["organization_id"],
                AuditLogORM.resource_type == "api_key"))).scalars().all()
    rows = run(_rows())
    assert {"api_key.created", "api_key.rotated", "api_key.revoked"} <= {r.action for r in rows}
    dump = json.dumps([r.metadata_json for r in rows], default=str)
    for secret in (old["key"], new["key"], hashlib.sha256(old["key"].encode()).hexdigest()):
        assert secret not in dump


# ══════════════════════════════════════════════════════════════════════════════
# Rate limits & usage
# ══════════════════════════════════════════════════════════════════════════════

def test_company_quota_is_shared_across_keys(client, org):
    assert client.patch("/settings/plan", json={"api_rate_limit": 3}, headers=org["h"]).status_code == 200
    a = make_key(client, org, name="a")["key"]
    b = make_key(client, org, name="b")["key"]
    assert client.get("/v1/tickets/TKT-1", headers=K(a)).status_code == 404
    assert client.get("/v1/tickets/TKT-1", headers=K(a)).status_code == 404
    assert client.get("/v1/tickets/TKT-1", headers=K(b)).status_code == 404
    # a brand-new key does not add capacity
    c = make_key(client, org, name="c")["key"]
    r = client.get("/v1/tickets/TKT-1", headers=K(c))
    assert r.status_code == 429
    assert r.headers["X-RateLimit-Scope"] == "organization" and int(r.headers["Retry-After"]) >= 1


def test_per_key_limit_protects_other_keys(client, org, monkeypatch):
    monkeypatch.setattr(settings, "API_KEY_RATE_LIMIT_TEST_PER_MINUTE", 2)
    noisy = make_key(client, org, env="test", name="noisy")["key"]
    quiet = make_key(client, org, env="test", name="quiet")["key"]
    assert client.get("/v1/tickets/TKT-1", headers=K(noisy)).status_code == 404
    assert client.get("/v1/tickets/TKT-1", headers=K(noisy)).status_code == 404
    r = client.get("/v1/tickets/TKT-1", headers=K(noisy))
    assert r.status_code == 429 and r.headers["X-RateLimit-Scope"] == "key"
    assert client.get("/v1/tickets/TKT-1", headers=K(quiet)).status_code == 404


def test_refused_request_does_not_consume_company_quota(client, org, monkeypatch):
    monkeypatch.setattr(settings, "API_KEY_RATE_LIMIT_PRODUCTION_PER_MINUTE", 1)
    client.patch("/settings/plan", json={"api_rate_limit": 3}, headers=org["h"])
    a = make_key(client, org, name="a")["key"]
    b = make_key(client, org, name="b")["key"]
    assert client.get("/v1/tickets/TKT-1", headers=K(a)).status_code == 404
    for _ in range(5):  # refused by the key limit, must not eat company quota
        assert client.get("/v1/tickets/TKT-1", headers=K(a)).status_code == 429
    assert client.get("/v1/tickets/TKT-1", headers=K(b)).status_code == 404


def test_usage_attributed_per_key_and_environment_and_kept_after_revoke(client, org):
    live = make_key(client, org, name="live")
    test = make_key(client, org, env="test", name="test", scopes=["tickets:read"])
    new_ticket(client, live["key"])
    client.get("/v1/tickets/TKT-NOPE", headers=K(live["key"]))       # 404
    client.post("/v1/tickets", json={"title": "x", "message": "y"}, headers=K(test["key"]))  # 403

    u = client.get(f"/api-keys/{live['id']}/usage", headers=org["h"]).json()
    assert u["requests"] == 2 and u["errors"] == 1 and u["error_rate"] == 0.5
    assert u["environment"] == "production" and u["last_used_at"]

    client.delete(f"/api-keys/{live['id']}", headers=org["h"])
    summary = client.get("/api-keys/usage", headers=org["h"]).json()
    assert summary["organization"]["requests"] == 3
    assert summary["by_environment"]["production"]["requests"] == 2
    assert summary["by_environment"]["test"]["requests"] == 1
    by_key = {row["key_id"]: row["requests"] for row in summary["by_key"]}
    assert by_key == {live["id"]: 2, test["id"]: 1}  # revoked key keeps its history


def test_last_used_at_not_written_on_every_request(client, org, session_factory):
    key = make_key(client, org)
    client.get("/v1/tickets/TKT-1", headers=K(key["key"]))
    first = db_get(session_factory, ApiKeyORM, key["id"]).last_used_at
    client.get("/v1/tickets/TKT-1", headers=K(key["key"]))
    assert first is not None
    assert db_get(session_factory, ApiKeyORM, key["id"]).last_used_at == first


# ══════════════════════════════════════════════════════════════════════════════
# Secrets
# ══════════════════════════════════════════════════════════════════════════════

def test_only_hash_is_stored_and_secret_shown_once(client, org, session_factory):
    created = make_key(client, org)
    full = created["key"]
    row = db_get(session_factory, ApiKeyORM, created["id"])
    assert row.key_hash == hashlib.sha256(full.encode()).hexdigest()
    row_dump = json.dumps({c.name: getattr(row, c.name) for c in row.__table__.columns}, default=str)
    assert full not in row_dump
    secret_part = full.rsplit("_", 1)[-1]
    assert secret_part not in row_dump

    for body in (client.get("/api-keys", headers=org["h"]).json(),
                 client.get(f"/api-keys/{created['id']}", headers=org["h"]).json()):
        dumped = json.dumps(body)
        assert full not in dumped and row.key_hash not in dumped and '"key":' not in dumped
    listed = client.get(f"/api-keys/{created['id']}", headers=org["h"]).json()
    assert listed["masked_key"].startswith("relayai_live_") and listed["masked_key"].endswith("••••")


def test_secret_never_logged(client, org, caplog):
    caplog.set_level(logging.DEBUG)
    full = make_key(client, org)["key"]
    new_ticket(client, full)
    client.get("/v1/tickets/TKT-NOPE", headers=K(full))
    client.get("/v1/tickets/TKT-NOPE", headers=K(full[:-1] + "x"))
    secret_part = full.rsplit("_", 1)[-1]
    for rec in caplog.records:
        text = rec.getMessage() + " " + json.dumps(getattr(rec, "__dict__", {}), default=str)
        assert secret_part not in text


def test_invalid_keys_rejected(client, org):
    full = make_key(client, org)["key"]
    bad = [
        "",
        "nonsense",
        full[:-1] + ("A" if full[-1] != "A" else "B"),               # wrong secret
        full.replace("relayai_live_", "relayai_test_", 1),           # environment marker tampered
        "relayai_live_zzzzzzzz_" + "x" * 43,                         # unknown lookup id
        "relay_" + full[len("relayai_live_"):],                       # legacy shape, wrong hash
    ]
    for value in bad:
        r = client.get("/v1/tickets/TKT-1", headers={"X-API-Key": value} if value else {})
        assert r.status_code == 401, value
        assert full not in r.text


def test_legacy_relay_keys_keep_working_until_expiry(client, org, session_factory):
    legacy = "relay_ab12cd34_legacysecretvalue"

    async def _insert():
        async with session_factory() as db:
            db.add(ApiKeyORM(
                id="AK-LEGACY", organization_id=org["organization_id"], name="legacy",
                key_prefix="ab12cd34", key_hash=hashlib.sha256(legacy.encode()).hexdigest(),
                scopes=["tickets:read", "tickets:write", "customers:write"], environment="production",
                is_active=True, expires_at=utc_now() + timedelta(days=365),
            ))
            await db.commit()
    run(_insert())
    t = new_ticket(client, legacy)
    assert client.get(f"/v1/tickets/{t['id']}", headers=K(legacy)).status_code == 200
    # rotation of a legacy key issues a new-format key with the same scopes
    new = client.post("/api-keys/AK-LEGACY/rotate", headers=org["h"]).json()
    assert new["key"].startswith("relayai_live_")
    assert new["scopes"] == ["tickets:read", "tickets:write", "customers:write"]


# ══════════════════════════════════════════════════════════════════════════════
# Management permissions
# ══════════════════════════════════════════════════════════════════════════════

def test_management_permissions_and_isolation(client, org, monkeypatch):
    sent = []
    monkeypatch.setattr("app.api.invitations.send_invitation_email", lambda **kw: sent.append(kw) or True)

    def member(email, role):
        r = client.post("/invitations", json={"email": email, "role": role}, headers=org["h"])
        assert r.status_code == 201
        acc = client.post("/invitations/accept",
                          json={"token": sent[-1]["plain_token"], "name": role, "password": PW})
        return H(acc.json()["access_token"])

    dev, viewer = member("dev@keys.example.com", "developer"), member("view@keys.example.com", "viewer")
    admin_key = make_key(client, org, name="admin-made")

    # developer manages any org key, including ones an admin created
    dkey = client.post("/api-keys", json={"name": "dev", "scopes": RW}, headers=dev).json()
    assert client.post(f"/api-keys/{admin_key['id']}/rotate", headers=dev).status_code == 201
    # viewer reads metadata only
    assert client.get("/api-keys", headers=viewer).status_code == 200
    assert client.get(f"/api-keys/{dkey['id']}/usage", headers=viewer).status_code == 200
    assert client.post("/api-keys", json={"name": "v", "scopes": RW}, headers=viewer).status_code == 403
    assert client.post(f"/api-keys/{dkey['id']}/rotate", headers=viewer).status_code == 403
    assert client.delete(f"/api-keys/{dkey['id']}", headers=viewer).status_code == 403
    # admin keeps control of keys a developer created
    assert client.delete(f"/api-keys/{dkey['id']}", headers=org["h"]).status_code == 204
    listed = {k["id"]: k for k in client.get("/api-keys", headers=org["h"]).json()}
    assert listed[dkey["id"]]["created_by_name"] == "developer"

    other = signup(client, "Other Co", "o@other-keys.example.com")
    for method, path in (("get", f"/api-keys/{dkey['id']}"), ("get", f"/api-keys/{dkey['id']}/usage"),
                         ("post", f"/api-keys/{admin_key['id']}/rotate"), ("delete", f"/api-keys/{admin_key['id']}")):
        assert getattr(client, method)(path, headers=other["h"]).status_code == 404, path


# ══════════════════════════════════════════════════════════════════════════════
# Rate limiter backends (unit level)
# ══════════════════════════════════════════════════════════════════════════════

import os  # noqa: E402

from app.core.api_key_rate_limit import ApiKeyRateLimiter  # noqa: E402


def test_memory_limiter_window_resets():
    now = [1_000_020.0]
    lim = ApiKeyRateLimiter(None, clock=lambda: now[0])
    args = dict(organization_id="O", environment="test", key_id="K", org_limit=5, key_limit=2)
    assert run(lim.check(**args)).allowed
    assert run(lim.check(**args)).allowed
    d = run(lim.check(**args))
    assert not d.allowed and d.limited_by == "key" and 1 <= d.retry_after <= 60
    now[0] += 60  # next window
    assert run(lim.check(**args)).allowed


def test_unreachable_redis_degrades_to_memory_policy():
    lim = ApiKeyRateLimiter("redis://127.0.0.1:1/0")  # nothing listens on port 1
    args = dict(organization_id="O", environment="production", key_id="K", org_limit=1, key_limit=10)
    assert run(lim.check(**args)).allowed
    d = run(lim.check(**args))
    assert not d.allowed and d.limited_by == "organization"


REDIS_URL = os.environ.get("RELAYAI_TEST_REDIS_URL")


@pytest.mark.skipif(not REDIS_URL, reason="RELAYAI_TEST_REDIS_URL not set")
def test_redis_limiter_is_atomic_and_keys_include_org_env_key():
    import secrets as _s

    import redis.asyncio as aioredis

    prefix = f"relayai:test:{_s.token_hex(4)}"

    async def body():
        lim = ApiKeyRateLimiter(REDIS_URL, prefix=prefix)
        args = dict(organization_id="ORG-R", environment="test", key_id="AK-1", org_limit=5, key_limit=3)
        results = await asyncio.gather(*[lim.check(**args) for _ in range(10)])
        assert sum(r.allowed for r in results) == 3  # key cap, exactly, under concurrency
        other = await lim.check(organization_id="ORG-R", environment="test", key_id="AK-2",
                                org_limit=5, key_limit=3)
        assert other.allowed  # refused requests consumed no company quota (3 + 1 <= 5)
        r = aioredis.from_url(REDIS_URL, decode_responses=True)
        try:
            keys = sorted(await r.keys(f"{prefix}:*"))
            assert any(k.startswith(f"{prefix}:org:ORG-R:") for k in keys)
            assert any(k.startswith(f"{prefix}:key:ORG-R:test:AK-1:") for k in keys)
            ttls = [await r.ttl(k) for k in keys]
            assert ttls and all(0 < t <= 61 for t in ttls)
            if keys:
                await r.delete(*keys)
        finally:
            await r.aclose()

    run(body())
