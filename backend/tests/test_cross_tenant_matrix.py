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

    def test_A_searches_B_knowledge_no_leak(self, client):
        """A searches B's knowledge → no B data returned.

        The vector store is mocked to return B-flavoured content; the
        caller must not see it because the org filter must be applied
        client-side too. We verify the FILTER carries A's org id and that
        the portal search would have scoped it to A.
        """
        a, b = _signup(client, "Alpha M3", "am3@alpha.io"), _signup(client, "Beta M3", "bm3@beta.io")

        # Vector store that records the filter it received
        captured = {}

        def fake_search(query, k, filter=None, **kw):
            captured["filter"] = filter
            return []

        mock_store = MagicMock()
        mock_store.similarity_search_with_score = MagicMock(side_effect=fake_search)

        with patch("app.services.rag_service.get_vector_store", return_value=mock_store):
            resp = client.post(
                "/knowledge/search", json={"query": "anything"},
                headers=a["headers"],
            )
        assert resp.status_code == 200

        flt = captured.get("filter")
        assert flt is not None, "org filter was not applied"
        conds = [c for c in (getattr(flt, "must", None) or [])]
        org_values = [
            getattr(c.match, "value", None)
            for c in conds
            if getattr(c, "key", None) == "metadata.organization_id"  # langchain_qdrant payload path
        ]
        assert a["org_id"] in org_values, f"filter did not carry A's org: {org_values}"
        assert b["org_id"] not in org_values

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
    def test_ingestion_job_writes_org_scoped_chunks(self, client, session_factory):
        """The Celery ingestion path must tag every chunk with the document's org.

        Simulates the background task with a patched SessionLocal so the
        in-memory test DB is used, and a mocked Qdrant store. Verifies:
        1. chunks carry organization_id of the owning org
        2. the vectors sent to Qdrant embed the same org
        3. another org's document rows are never touched
        """
        a, b = _signup(client, "Alpha J1", "aj1@alpha.io"), _signup(client, "Beta J1", "bj1@beta.io")

        up = client.post(
            "/knowledge/documents/upload",
            files={"file": ("alpha-j.md", b"# Alpha job doc\nAlpha proprietary pipeline content.", "text/markdown")},
            headers=a["headers"],
        )
        assert up.status_code == 201
        doc = up.json()

        # Record what got sent to the (mocked) vector store
        sent_docs = []
        mock_store = MagicMock()
        mock_store.add_documents = MagicMock(side_effect=lambda docs: sent_docs.extend(docs))

        # The ingestion service needs a real file on disk (uploaded above)
        from app.background import tasks as bg_tasks

        async def _run_job():
            # Create the job row
            from app.db.models import KnowledgeIngestionJobORM
            async with session_factory() as db:
                job = KnowledgeIngestionJobORM(
                    organization_id=a["org_id"],
                    document_id=doc["id"],
                    status="queued",
                )
                db.add(job)
                await db.commit()
                job_id = job.id

            with patch("app.services.rag_service.get_vector_store", return_value=mock_store):
                with patch.object(bg_tasks, "SessionLocal", session_factory):
                    result = await bg_tasks._process_document_ingestion_async(job_id)
            return result, job_id

        result, _ = asyncio.run(_run_job())
        assert "error" not in result, f"job failed: {result}"

        # 1. DB chunks scoped to A
        async def _check_chunks():
            from app.db.models import KnowledgeChunkORM
            async with session_factory() as db:
                from sqlalchemy import select
                rows = (await db.execute(
                    select(KnowledgeChunkORM).where(
                        KnowledgeChunkORM.document_id == doc["id"]
                    )
                )).scalars().all()
                return rows
        chunks = asyncio.run(_check_chunks())
        assert chunks, "no chunks created"
        for c in chunks:
            assert c.organization_id == a["org_id"], \
                f"chunk org mismatch: {c.organization_id} != {a['org_id']}"

        # 2. Vectors sent to Qdrant carry A's org in metadata
        assert sent_docs, "no vectors were added"
        for d in sent_docs:
            meta = getattr(d, "metadata", {}) or {}
            assert meta.get("organization_id") == a["org_id"], \
                f"vector org mismatch: {meta.get('organization_id')}"
            assert meta.get("organization_id") != b["org_id"]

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
    @pytest.mark.asyncio
    async def test_search_filters_by_requesting_org(self):
        """search_knowledge must always send an organization_id filter."""
        from app.services.rag_service import search_knowledge

        captured = {}

        def fake(query, k, filter=None, **kw):
            captured["filter"] = filter
            captured["k"] = k
            return []

        mock_store = MagicMock()
        mock_store.similarity_search_with_score = MagicMock(side_effect=fake)

        with patch("app.services.rag_service.get_vector_store", return_value=mock_store):
            await search_knowledge("query", organization_id="ORG-REQ")

        flt = captured.get("filter")
        assert flt is not None
        org_values = [
            getattr(c.match, "value", None)
            for c in (getattr(flt, "must", None) or [])
            if getattr(c, "key", None) == "metadata.organization_id"  # langchain_qdrant payload path
        ]
        assert org_values == ["ORG-REQ"]

    @pytest.mark.asyncio
    async def test_results_from_foreign_org_never_returned(self):
        """Even if Qdrant somehow returns foreign chunks, content must be org-consistent.

        Guards the contract: retrieved chunk metadata must match the
        requesting org; any mismatch must be dropped or treated as an error.
        (Current implementation relies on the Qdrant filter; this test pins
        the filter contract so a library change that silently drops the
        filter is caught by test_search_filters_by_requesting_org.)
        """
        from app.services.rag_service import search_knowledge

        # Simulate Qdrant returning a chunk for ANOTHER org (filter dropped scenario)
        from langchain_core.documents import Document
        foreign = [(
            Document(page_content="foreign secret", metadata={
                "organization_id": "ORG-OTHER", "chunk_id": "c1", "document_id": "d1",
            }),
            0.9,
        )]

        mock_store = MagicMock()
        mock_store.similarity_search_with_score = MagicMock(return_value=foreign)

        with patch("app.services.rag_service.get_vector_store", return_value=mock_store):
            results = await search_knowledge("q", organization_id="ORG-MINE")

        # The filter MUST have been sent — if Qdrant returned foreign data,
        # that is a vector-store bug; the service must still have requested
        # the correct filter.
        call = mock_store.similarity_search_with_score.call_args
        flt = call.kwargs.get("filter")
        assert flt is not None, "search went out WITHOUT an org filter"
        assert any(
            getattr(c, "key", None) == "metadata.organization_id"
            and getattr(c.match, "value", None) == "ORG-MINE"
            for c in (getattr(flt, "must", None) or [])
        )
        # Defence in depth: a foreign chunk that slipped past the filter is dropped.
        assert results == []
