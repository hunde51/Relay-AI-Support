"""Cross-tenant security matrix — the acceptance scenario list.

Scenario                              | Expected
--------------------------------------+------------------------------
A accesses A's tickets                | 200
A accesses B's tickets                 | 404 or 403
A searches B's knowledge              | No B data returned
A accesses B's API key                | Denied
Anonymous user uploads a document     | Denied (401)
Invalid API key sends request          | 401
User without admin permission modifies | 403

Plus background jobs and vector retrieval cross-tenant leakage tests.
"""
import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


# ── helpers ──────────────────────────────────────────────────────────────────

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
        "token": data["access_token"],
        "headers": {"Authorization": f"Bearer {data['access_token']}"},
    }


def _ingest(client, org, content: bytes, name: str = "kb.txt") -> dict:
    """Upload and ingest a document through the real pipeline (conftest index)."""
    up = client.post("/knowledge/documents/upload", files={"file": (name, content, "text/plain")},
                     headers=org["headers"])
    assert up.status_code == 201, up.text
    r = client.post(f"/knowledge/documents/{up.json()['id']}/ingest", headers=org["headers"])
    assert r.json()["status"] == "ingested", r.text
    return r.json()["document"]



def _create_key(client, org, name, scopes):
    resp = client.post(
        "/api-keys",
        json={"name": name, "environment": "test", "scopes": scopes},
        headers=org["headers"],
    )
    assert resp.status_code == 201
    return resp.json()


def _make_member(session_factory, org_id, role, email):
    """Insert a member with a given role directly, then return login credentials."""
    import asyncio
    from passlib.context import CryptContext
    ctx = CryptContext(schemes=["bcrypt"], deprecated="auto")

    async def _seed():
        from app.models.org import UserORM
        async with session_factory() as db:
            db.add(UserORM(
                organization_id=org_id,
                name=f"Member {role}",
                email=email,
                role=role,
                password_hash=ctx.hash("MemberPass1!"),
                is_active=True,
            ))
            await db.commit()
    asyncio.run(_seed())
    return {"email": email, "password": "MemberPass1!"}


def _login(client, creds):
    resp = client.post("/auth/login", json=creds)
    assert resp.status_code == 200, resp.text
    tok = resp.json()["access_token"]
    return {"Authorization": f"Bearer {tok}"}


# ══════════════════════════════════════════════════════════════════════════════
# THE MATRIX
# ══════════════════════════════════════════════════════════════════════════════


class TestAccessMatrix:
    def test_A_accesses_own_tickets(self, client):
        """A accesses A's tickets → 200."""
        a = _signup(client, "Alpha M1", "am1@alpha.io")
        t = client.post(
            "/tickets", json={"title": "Alpha own", "message": "mine"},
            headers=a["headers"],
        )
        assert t.status_code == 201
        tid = t.json()["id"]

        assert client.get(f"/tickets/{tid}", headers=a["headers"]).status_code == 200
        listing = client.get("/tickets", headers=a["headers"])
        assert listing.status_code == 200

    def test_A_accesses_B_tickets(self, client):
        """A accesses B's tickets → 404/403."""
        a, b = _signup(client, "Alpha M2", "am2@alpha.io"), _signup(client, "Beta M2", "bm2@beta.io")
        t = client.post(
            "/tickets", json={"title": "B secret", "message": "beta only"},
            headers=b["headers"],
        )
        tid = t.json()["id"]

        r = client.get(f"/tickets/{tid}", headers=a["headers"])
        assert r.status_code in (403, 404), f"leak: {r.status_code}"
        # listing must not contain B's ticket either
        listing = client.get("/tickets", headers=a["headers"]).json()
        items = listing.get("items", listing) if isinstance(listing, dict) else listing
        assert all(i["id"] != tid for i in items)

    def test_A_searches_B_knowledge_no_leak(self, client, knowledge_index):
        """A searches B's knowledge → no B data returned.

        Both orgs have live indexes in a real in-memory Qdrant. A searches
        with B's exact text (score 1.0 with deterministic embeddings): the
        filter carries A's org and nothing of B's comes back.
        """
        a, b = _signup(client, "Alpha M3", "am3@alpha.io"), _signup(client, "Beta M3", "bm3@beta.io")
        _ingest(client, a, b"Alpha public FAQ content.")
        secret = "Beta confidential roadmap."
        _ingest(client, b, secret.encode())

        captured = {}
        real = knowledge_index.store.similarity_search_with_score

        def spy(query, k, filter=None, **kw):
            captured["filter"] = filter
            return real(query, k=k, filter=filter)

        with patch.object(knowledge_index.store, "similarity_search_with_score", spy):
            resp = client.post("/knowledge/search", json={"query": secret}, headers=a["headers"])
        assert resp.status_code == 200
        assert resp.json()["results"] == []

        flt = captured.get("filter")
        assert flt is not None, "org filter was not applied"
        org_values = [
            getattr(c.match, "value", None)
            for c in (getattr(flt, "must", None) or [])
            if getattr(c, "key", None) == "metadata.organization_id"  # langchain_qdrant payload path
        ]
        assert org_values == [a["org_id"]]
        # B still finds its own document.
        assert client.post("/knowledge/search", json={"query": secret}, headers=b["headers"]).json()["results"]

    def test_A_accesses_B_api_key(self, client):
        """A accesses B's API key → denied."""
        a, b = _signup(client, "Alpha M4", "am4@alpha.io"), _signup(client, "Beta M4", "bm4@beta.io")
        key_b = _create_key(client, b, "B Key", ["tickets:read"])

        # A's key list has no B key
        keys_a = client.get("/api-keys", headers=a["headers"]).json()
        assert all(k["id"] != key_b["id"] for k in keys_a)
        # A cannot delete or rotate B's key
        assert client.delete(f"/api-keys/{key_b['id']}", headers=a["headers"]).status_code == 404
        assert client.post(f"/api-keys/{key_b['id']}/rotate", headers=a["headers"]).status_code == 404

    def test_anonymous_upload_denied(self, client):
        """Anonymous user uploads a document → denied."""
        r = client.post(
            "/knowledge/documents/upload",
            files={"file": ("x.md", b"# anon", "text/markdown")},
        )
        assert r.status_code == 401

    def test_invalid_api_key_request(self, client):
        """Invalid API key sends request → 401."""
        assert client.get(
            "/v1/tickets/TKT-X", headers={"X-API-Key": "relay_dead_beacon"}
        ).status_code == 401
        # missing key entirely
        assert client.get("/v1/tickets/TKT-X").status_code == 401

    def test_non_admin_cannot_modify_team(self, client, session_factory):
        """User without admin permission modifies team → 403."""
        a = _signup(client, "Alpha M7", "am7@alpha.io")
        creds = _make_member(session_factory, a["org_id"], "developer", "dev@alpham7.test")
        dev_headers = _login(client, creds)

        # Developer tries to invite someone — must be denied
        r = client.post(
            "/invitations",
            json={"email": "victim@alpha.io", "role": "developer"},
            headers=dev_headers,
        )
        assert r.status_code == 403, f"developer invited someone: {r.status_code}"

        # Developer cannot revoke another member either (admin-only)
        r2 = client.get("/invitations", headers=dev_headers)
        # listing requires admin/manager too
        assert r2.status_code == 403


# ══════════════════════════════════════════════════════════════════════════════
# Background jobs — cross-tenant leakage
# ══════════════════════════════════════════════════════════════════════════════


class TestBackgroundJobIsolation:
    def test_ingestion_job_writes_org_scoped_chunks(self, client, session_factory, knowledge_index):
        """The Celery ingestion path must tag every chunk with the document's org.

        Runs the real background task (patched SessionLocal → in-memory test
        DB) against the real in-memory Qdrant. Verifies:
        1. chunks carry organization_id of the owning org
        2. the vectors written to Qdrant carry the same org
        3. another org's data is never touched
        """
        a, b = _signup(client, "Alpha J1", "aj1@alpha.io"), _signup(client, "Beta J1", "bj1@beta.io")

        up = client.post(
            "/knowledge/documents/upload",
            files={"file": ("alpha-j.md", b"# Alpha job doc\nAlpha proprietary pipeline content.", "text/markdown")},
            headers=a["headers"],
        )
        assert up.status_code == 201
        doc = up.json()

        from app.background import tasks as bg_tasks

        # Queue the job as if a broker accepted it, then run the worker code.
        with patch("app.services.knowledge_service.dispatch", return_value=True):
            job_id = client.post(f"/knowledge/documents/{doc['id']}/ingest", headers=a["headers"]).json()["job_id"]

        async def _run_job():
            with patch.object(bg_tasks, "SessionLocal", session_factory):
                return await bg_tasks._process_document_ingestion_async(job_id)

        result = asyncio.run(_run_job())
        assert result.status == "completed", result

        # 1. DB chunks scoped to A
        async def _check_chunks():
            from app.db.models import KnowledgeChunkORM
            async with session_factory() as db:
                from sqlalchemy import select
                return (await db.execute(
                    select(KnowledgeChunkORM).where(KnowledgeChunkORM.document_id == doc["id"])
                )).scalars().all()
        chunks = asyncio.run(_check_chunks())
        assert chunks, "no chunks created"
        for c in chunks:
            assert c.organization_id == a["org_id"], \
                f"chunk org mismatch: {c.organization_id} != {a['org_id']}"

        # 2. Vectors in Qdrant carry A's org in metadata
        points, _ = knowledge_index.client.scroll(knowledge_index.collection, limit=100, with_payload=True)
        assert points, "no vectors were added"
        for pt in points:
            meta = pt.payload["metadata"]
            assert meta["organization_id"] == a["org_id"]
            assert meta["organization_id"] != b["org_id"]
            assert meta["index_id"] == job_id and meta["document_id"] == doc["id"]

    def test_ai_run_background_only_processes_own_org_ticket(self, client, session_factory):
        """The AI-run background task must scope its writes to the run's org."""
        a = _signup(client, "Alpha J2", "aj2@alpha.io")

        t = client.post(
            "/tickets", json={"title": "AI job", "message": "run AI on this"},
            headers=a["headers"],
        )
        assert t.status_code == 201
        tid = t.json()["id"]

        from app.db.models import AIRunORM
        async def _seed_run():
            async with session_factory() as db:
                run = AIRunORM(
                    organization_id=a["org_id"],
                    ticket_id=tid,
                    status="queued",
                    model_name="gemini-1.5-flash",
                )
                db.add(run)
                await db.commit()
                return run.id
        run_id = asyncio.run(_seed_run())

        from app.background import tasks as bg_tasks
        async def _run():
            with patch.object(bg_tasks, "SessionLocal", session_factory):
                # AI is not enabled without GEMINI key in tests — expect a
                # graceful failure, but the run must stay org-attributed.
                await bg_tasks._process_ai_run_async(run_id)

        # The task must not raise and the run must remain A's
        asyncio.run(_run())
        async def _verify():
            async with session_factory() as db:
                from sqlalchemy import select
                run = (await db.execute(select(AIRunORM).where(AIRunORM.id == run_id))).scalar_one()
                return run
        run = asyncio.run(_verify())
        assert run.organization_id == a["org_id"]


# ══════════════════════════════════════════════════════════════════════════════
# Vector retrieval — cross-tenant leakage
# ══════════════════════════════════════════════════════════════════════════════


class TestVectorRetrievalIsolation:
    def test_search_filters_by_requesting_org(self, client, knowledge_index):
        """search_knowledge must always send an organization_id filter."""
        a = _signup(client, "Alpha V1", "av1@alpha.io")
        _ingest(client, a, b"Alpha vector content.")
        captured = {}
        real = knowledge_index.store.similarity_search_with_score

        def spy(query, k, filter=None, **kw):
            captured["filter"] = filter
            return real(query, k=k, filter=filter)

        with patch.object(knowledge_index.store, "similarity_search_with_score", spy):
            assert client.post("/knowledge/search", json={"query": "anything"}, headers=a["headers"]).status_code == 200

        flt = captured.get("filter")
        assert flt is not None
        org_values = [
            getattr(c.match, "value", None)
            for c in (getattr(flt, "must", None) or [])
            if getattr(c, "key", None) == "metadata.organization_id"  # langchain_qdrant payload path
        ]
        assert org_values == [a["org_id"]]

    def test_results_from_foreign_org_never_returned(self, client, session_factory):
        """Even if Qdrant somehow returns foreign chunks, they are dropped.

        Simulates a vector store that ignores the filter and returns a chunk
        of another org (even one claiming A's live index id): the service
        re-checks organization and liveness and drops it.
        """
        from langchain_core.documents import Document

        from app.db.models import KnowledgeDocumentVersionORM
        from app.services.rag_service import search_knowledge

        a = _signup(client, "Alpha V2", "av2@alpha.io")
        doc = _ingest(client, a, b"Alpha own content.")

        async def _version():
            async with session_factory() as db:
                return await db.get(KnowledgeDocumentVersionORM, doc["active_version_id"])
        index_id = asyncio.run(_version()).indexed_job_id

        foreign = [(
            Document(page_content="foreign secret", metadata={
                "organization_id": "ORG-OTHER", "chunk_id": "c1", "document_id": doc["id"], "index_id": index_id,
            }),
            0.9,
        )]
        mock_store = MagicMock()
        mock_store.similarity_search_with_score = MagicMock(return_value=foreign)

        async def _search():
            async with session_factory() as db:
                return await search_knowledge("q", organization_id=a["org_id"], db=db)

        with patch("app.services.rag_service.get_vector_store", return_value=mock_store):
            results = asyncio.run(_search())

        flt = mock_store.similarity_search_with_score.call_args.kwargs.get("filter")
        assert flt is not None, "search went out WITHOUT an org filter"
        assert any(
            getattr(c, "key", None) == "metadata.organization_id"
            and getattr(c.match, "value", None) == a["org_id"]
            for c in (getattr(flt, "must", None) or [])
        )
        # Defence in depth: a foreign chunk that slipped past the filter is dropped.
        assert results == []
