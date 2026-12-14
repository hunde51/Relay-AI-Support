import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from app.ai_engine.vector_store import get_embeddings, VECTOR_SIZE
from app.services.rag_service import _content_hash, search_knowledge


def _live(document_id="D1", index_id="ING-1"):
    """Pretend one live index exists (search only queries live index builds)."""
    info = {"document_id": document_id, "version_id": "KDV-1", "version_number": 1, "title": "T",
            "source_id": "SRC-1", "source_name": "S"}
    return patch("app.services.rag_service.live_indexes", AsyncMock(return_value={index_id: info}))


class TestEmbeddingModel:
    def test_embedding_model_is_text_embedding_004(self):
        embeddings = get_embeddings()
        assert embeddings.model == "models/text-embedding-004"

    def test_vector_size_is_768(self):
        assert VECTOR_SIZE == 768


class TestContentHash:
    def test_content_hash_sha256(self):
        h = _content_hash("hello world")
        assert isinstance(h, str)
        assert len(h) == 64

    def test_content_hash_deterministic(self):
        assert _content_hash("same text") == _content_hash("same text")

    def test_content_hash_differs(self):
        assert _content_hash("foo") != _content_hash("bar")


@pytest.mark.asyncio
async def test_search_knowledge_filters_by_org():
    mock_store = MagicMock()
    mock_store.similarity_search_with_score.return_value = []

    with patch("app.services.rag_service.get_vector_store", return_value=mock_store), _live():
        results = await search_knowledge(
            query="test query",
            top_k=4,
            organization_id="org-123",
            db=MagicMock(),
        )

    assert results == []
    call_args = mock_store.similarity_search_with_score.call_args
    assert call_args is not None
    filter_obj = call_args.kwargs.get("filter")
    assert filter_obj is not None
    conditions = filter_obj.must
    assert any(c.key == "metadata.organization_id" and c.match.value == "org-123" for c in conditions)


@pytest.mark.asyncio
async def test_search_knowledge_applies_score_threshold():
    from langchain_core.documents import Document

    mock_store = MagicMock()
    mock_store.similarity_search_with_score.return_value = [
        (Document(page_content="low relevance", metadata={"chunk_id": "c1", "source": "s1", "organization_id": "org-1",
                                                           "document_id": "D1", "index_id": "ING-1"}), 0.3),
        (Document(page_content="high relevance", metadata={"chunk_id": "c2", "source": "s2", "organization_id": "org-1",
                                                            "document_id": "D1", "index_id": "ING-1"}), 0.85),
        (Document(page_content="medium relevance", metadata={"chunk_id": "c3", "source": "s3", "organization_id": "org-1",
                                                              "document_id": "D1", "index_id": "ING-1"}), 0.6),
    ]

    with patch("app.services.rag_service.get_vector_store", return_value=mock_store), _live():
        results = await search_knowledge(
            query="test",
            organization_id="org-1",
            score_threshold=0.5,
            db=MagicMock(),
        )

    assert len(results) == 2
    scores = [r["score"] for r in results]
    assert all(s >= 0.5 for s in scores)
    assert results[0]["chunk_id"] == "c2"
    assert results[1]["chunk_id"] == "c3"


@pytest.mark.asyncio
async def test_search_knowledge_requires_org_id():
    """Unscoped search must be REJECTED — tenant isolation guard."""
    mock_store = MagicMock()
    mock_store.similarity_search_with_score.return_value = []

    with patch("app.services.rag_service.get_vector_store", return_value=mock_store):
        with pytest.raises(ValueError, match="organization_id is required"):
            await search_knowledge(query="test")

    # The vector store must never even be called for an unscoped search
    mock_store.similarity_search_with_score.assert_not_called()


@pytest.mark.asyncio
async def test_search_knowledge_scoped_filter_always_applied():
    mock_store = MagicMock()
    mock_store.similarity_search_with_score.return_value = []

    with patch("app.services.rag_service.get_vector_store", return_value=mock_store), _live():
        await search_knowledge(query="test", organization_id="ORG-A", db=MagicMock())

    call_args = mock_store.similarity_search_with_score.call_args
    assert call_args is not None
    filter_obj = call_args.kwargs.get("filter")
    assert filter_obj is not None, "organization filter must always be applied"
    conds = getattr(filter_obj, "must", None)
    assert conds, "filter must contain an organization_id condition"


class TestJobModelTracking:
    def test_ingestion_job_has_tracking_fields(self):
        from app.models.knowledge import KnowledgeIngestionJobORM
        cols = {c.name: c for c in KnowledgeIngestionJobORM.__table__.columns}
        assert "chunks_created" in cols
        assert "started_at" in cols
        assert "completed_at" in cols
        assert cols["chunks_created"].type.python_type is int

    def test_knowledge_document_has_checksum(self):
        from app.models.knowledge import KnowledgeDocumentORM
        cols = {c.name: c for c in KnowledgeDocumentORM.__table__.columns}
        assert "checksum" in cols

    def test_ai_response_has_citations(self):
        from app.models.ai import AIResponseORM
        cols = {c.name: c for c in AIResponseORM.__table__.columns}
        assert "citations" in cols


def _signup_headers(client, email="rag@example.com"):
    resp = client.post(
        "/organizations",
        json={
            "org_name": f"RAG Org {email}",
            "admin_email": email,
            "admin_name": "RAG Admin",
            "password": "Password123!",
        },
    )
    assert resp.status_code == 201
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


class TestChecksumSkip:
    def test_upload_creates_doc_with_checksum(self, client):
        headers = _signup_headers(client, "checksum1@example.com")
        resp = client.post("/knowledge/documents/upload", files={"file": ("test.txt", b"hello world")}, headers=headers)
        assert resp.status_code == 201
        data = resp.json()
        assert "checksum" in data
        assert data["checksum"] == "b94d27b9934d3e08a52e52d7da7dabfac484efe37a5380ee9088f7ace2efcde9"

    def test_reingest_same_file_checksum_skip(self, client, monkeypatch):
        headers = _signup_headers(client, "checksum2@example.com")
        # Ingestion runs the real pipeline against the in-memory index (conftest).

        # Create a source to reuse
        src = client.post("/knowledge/sources", params={"name": "ChecksumTest", "source_type": "file_upload"}, headers=headers)
        assert src.status_code == 201
        source_id = src.json()["id"]

        # Upload once with this source
        r1 = client.post("/knowledge/documents/upload", params={"source_id": source_id}, files={"file": ("test.txt", b"hello world")}, headers=headers)
        assert r1.status_code == 201
        doc_id1 = r1.json()["id"]

        # Ingest it — succeeds
        r_ingest = client.post(f"/knowledge/documents/{doc_id1}/ingest", headers=headers)
        assert r_ingest.status_code == 200

        # Upload same content again — REJECTED at upload time (org-wide checksum dedup)
        r2 = client.post("/knowledge/documents/upload", params={"source_id": source_id}, files={"file": ("test2.txt", b"hello world")}, headers=headers)
        assert r2.status_code == 409
        assert r2.json()["detail"]["code"] == "duplicate_document"


class TestCitationsAPI:
    def test_get_run_includes_citations(self, client):
        headers = _signup_headers(client, "citations@example.com")
        # Create a ticket
        r = client.post("/tickets", json={"title": "Citation test", "message": "test"}, headers=headers)
        assert r.status_code == 201
        ticket_id = r.json()["id"]

        # Run AI
        r_run = client.post(f"/ai/tickets/{ticket_id}/run", headers=headers)
        assert r_run.status_code == 200
        run_id = r_run.json()["run_id"]

        # Get run
        r_get = client.get(f"/ai/runs/{run_id}", headers=headers)
        assert r_get.status_code == 200
        data = r_get.json()
        assert "citations" in data
