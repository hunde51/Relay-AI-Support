import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from app.ai_engine.vector_store import get_embeddings
from app.services.rag_service import _content_hash, search_knowledge


def _live(document_id="D1", index_id="ING-1"):
    """Pretend one live index exists (search only queries live index builds)."""
    info = {"document_id": document_id, "version_id": "KDV-1", "version_number": 1, "title": "T",
            "source_id": "SRC-1", "source_name": "S"}
    return patch("app.services.rag_service.live_indexes", AsyncMock(return_value={index_id: info}))


class TestEmbeddingModel:
    def test_embedding_model_is_gemini_embedding_001(self):
        """Doc 21, D1: text-embedding-004 returns 404; gemini-embedding-001 at 768 dimensions."""
        embeddings = get_embeddings()
        assert embeddings.model.endswith("gemini-embedding-001")

    def test_vector_size_is_768(self):
        assert get_embeddings().output_dimensionality == 768


class TestContentHash:
    def test_content_hash_sha256(self):
        h = _content_hash("hello world")
        assert isinstance(h, str)
        assert len(h) == 64

    def test_content_hash_deterministic(self):
        assert _content_hash("same text") == _content_hash("same text")

    def test_content_hash_differs(self):
        assert _content_hash("foo") != _content_hash("bar")


def _point(content, score, **meta):
    from types import SimpleNamespace

    return SimpleNamespace(payload={"page_content": content, "metadata": meta}, score=score)


def _mock_index(points=()):
    """Doc 21: search embeds the query and calls ``client.query_points`` on ``get_index()``."""
    from types import SimpleNamespace

    client = MagicMock()
    client.query_points.return_value = SimpleNamespace(points=list(points))
    return client, patch.multiple(
        "app.services.rag_service",
        get_index=MagicMock(return_value=(client, "kb_test")),
        embed_query=MagicMock(return_value=[0.1] * 768),
    )


@pytest.mark.asyncio
async def test_search_knowledge_filters_by_org():
    client, patches = _mock_index()
    with patches, _live():
        results = await search_knowledge(
            query="test query",
            top_k=4,
            organization_id="org-123",
            db=MagicMock(),
        )

    assert results == []
    call_args = client.query_points.call_args
    assert call_args is not None
    filter_obj = call_args.kwargs.get("query_filter")
    assert filter_obj is not None
    conditions = filter_obj.must
    assert any(c.key == "metadata.organization_id" and c.match.value == "org-123" for c in conditions)
    assert any(c.key == "metadata.index_id" and c.match.any == ["ING-1"] for c in conditions)


@pytest.mark.asyncio
async def test_search_knowledge_applies_score_threshold():
    meta = {"organization_id": "org-1", "document_id": "D1", "index_id": "ING-1"}
    client, patches = _mock_index([
        _point("high relevance", 0.85, chunk_id="c2", source="s2", **meta),
        _point("medium relevance", 0.6, chunk_id="c3", source="s3", **meta),
        _point("low relevance", 0.3, chunk_id="c1", source="s1", **meta),  # re-checked even if Qdrant returned it
    ])
    with patches, _live():
        results = await search_knowledge(
            query="test",
            organization_id="org-1",
            score_threshold=0.5,
            db=MagicMock(),
        )

    assert client.query_points.call_args.kwargs["score_threshold"] == 0.5  # applied inside Qdrant
    assert len(results) == 2
    scores = [r["score"] for r in results]
    assert all(s >= 0.5 for s in scores)
    assert results[0]["chunk_id"] == "c2"
    assert results[1]["chunk_id"] == "c3"


@pytest.mark.asyncio
async def test_search_knowledge_default_threshold_is_configured_value():
    from app.core.config import settings

    client, patches = _mock_index()
    with patches, _live():
        await search_knowledge(query="test", organization_id="org-1", db=MagicMock())
    assert client.query_points.call_args.kwargs["score_threshold"] == settings.KNOWLEDGE_SCORE_THRESHOLD == 0.63


@pytest.mark.asyncio
async def test_search_knowledge_requires_org_id():
    """Unscoped search must be REJECTED — tenant isolation guard."""
    client, patches = _mock_index()
    with patches:
        with pytest.raises(ValueError, match="organization_id is required"):
            await search_knowledge(query="test")

    # The vector store must never even be called for an unscoped search
    client.query_points.assert_not_called()


@pytest.mark.asyncio
async def test_search_knowledge_scoped_filter_always_applied():
    client, patches = _mock_index()
    with patches, _live():
        await search_knowledge(query="test", organization_id="ORG-A", db=MagicMock())

    call_args = client.query_points.call_args
    assert call_args is not None
    filter_obj = call_args.kwargs.get("query_filter")
    assert filter_obj is not None, "organization filter must always be applied"
    conds = getattr(filter_obj, "must", None)
    assert conds, "filter must contain an organization_id condition"


@pytest.mark.asyncio
async def test_search_missing_collection_returns_empty_other_errors_raise():
    client, patches = _mock_index()
    client.query_points.side_effect = RuntimeError("boom")
    client.collection_exists.return_value = False
    with patches, _live():
        assert await search_knowledge(query="test", organization_id="ORG-A", db=MagicMock()) == []
    client.collection_exists.return_value = True
    with patches, _live(), pytest.raises(RuntimeError):
        await search_knowledge(query="test", organization_id="ORG-A", db=MagicMock())


@pytest.mark.asyncio
async def test_search_results_carry_positions_and_drop_duplicate_content():
    meta = {"organization_id": "org-1", "document_id": "D1", "index_id": "ING-1", "source": "s"}
    pos = {"page_start": 2, "page_end": 2, "char_start": 10, "char_end": 40}
    _, patches = _mock_index([
        _point("Refunds within 30 days.", 0.9, chunk_id="c1", content_hash="h1", **meta, **pos),
        _point("Refunds within 30 days.", 0.8, chunk_id="c9", content_hash="h1", **meta, **pos),
        _point("Other text.", 0.7, chunk_id="c2", content_hash="h2", **meta),
    ])
    with patches, _live():
        results = await search_knowledge(query="refund", organization_id="org-1", db=MagicMock())
    assert [r["chunk_id"] for r in results] == ["c1", "c2"]
    assert results[0]["citation"] == {"document_id": "D1", "version_id": "KDV-1", "chunk_id": "c1", "source": "s", **pos}
    assert {k: results[0][k] for k in pos} == pos
    assert results[1]["page_start"] is None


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


# ── Doc 21, stage 2: configuration and model layer ───────────────────────────

class TestEmbeddingConfig:
    def test_settings_defaults(self):
        from app.core.config import settings

        assert settings.EMBEDDING_PROVIDER == "google-genai"
        assert settings.EMBEDDING_MODEL == "gemini-embedding-001"
        assert settings.EMBEDDING_DIMENSIONS == 768
        assert settings.EMBEDDING_BATCH_SIZE == 64
        assert settings.KNOWLEDGE_CHUNK_SIZE == 800 and settings.KNOWLEDGE_CHUNK_OVERLAP == 120
        assert settings.KNOWLEDGE_SCORE_THRESHOLD == 0.63  # calibrated, doc 21 §10
        assert settings.KNOWLEDGE_CONTEXT_MAX_CHARS == 6000
        assert settings.KNOWLEDGE_MAX_PDF_PAGES == 500
        assert settings.LLM_MODEL == "gemini-flash-latest"
        assert settings.LLM_REQUEST_TIMEOUT_SECONDS == 60.0

    @pytest.mark.parametrize("overrides", [
        {"EMBEDDING_PROVIDER": "openai"},
        {"EMBEDDING_DIMENSIONS": 512},
        {"EMBEDDING_BATCH_SIZE": 0},
        {"EMBEDDING_BATCH_SIZE": 101},
        {"EMBEDDING_REQUEST_TIMEOUT_SECONDS": 0},
        {"KNOWLEDGE_CHUNK_SIZE": 99},
        {"KNOWLEDGE_CHUNK_SIZE": 4001},
        {"KNOWLEDGE_CHUNK_OVERLAP": -1},
        {"KNOWLEDGE_CHUNK_SIZE": 800, "KNOWLEDGE_CHUNK_OVERLAP": 400},
        {"KNOWLEDGE_SCORE_THRESHOLD": 1.0},
        {"KNOWLEDGE_SCORE_THRESHOLD": -0.1},
        {"KNOWLEDGE_CONTEXT_MAX_CHARS": 999},
        {"KNOWLEDGE_MAX_PDF_PAGES": 0},
        {"KNOWLEDGE_DOCX_MAX_COMPRESSION_RATIO": 0.5},
        {"LLM_MODEL": "  "},
        {"LLM_REQUEST_TIMEOUT_SECONDS": 0},
        {"LLM_REQUEST_TIMEOUT_SECONDS": 601},
    ])
    def test_invalid_settings_are_rejected(self, overrides):
        from pydantic import ValidationError

        from app.core.config import Settings

        with pytest.raises(ValidationError):
            Settings(**overrides)

    def test_valid_settings_accepted(self):
        from app.core.config import Settings

        s = Settings(EMBEDDING_DIMENSIONS=1536, KNOWLEDGE_CHUNK_SIZE=1000, KNOWLEDGE_CHUNK_OVERLAP=499,
                     KNOWLEDGE_SCORE_THRESHOLD=0.0)
        assert s.EMBEDDING_DIMENSIONS == 1536 and s.KNOWLEDGE_CHUNK_OVERLAP == 499


class TestEmbeddingSignature:
    def test_descriptor_matches_d2(self):
        from app.ai_engine.vector_store import embedding_descriptor

        assert embedding_descriptor() == {
            "descriptor_version": 1, "provider": "google-genai", "model": "gemini-embedding-001",
            "dimensions": 768, "distance": "cosine", "document_task_type": "RETRIEVAL_DOCUMENT",
            "query_task_type": "RETRIEVAL_QUERY", "normalization": "none-cosine-distance",
            "input_format": "chunk-text-v1", "text_normalization": "nfkc-v1",
        }

    def test_signature_and_collection_name_format(self):
        import hashlib
        import json

        from app.ai_engine.vector_store import collection_name, embedding_descriptor, embedding_signature

        d = embedding_descriptor()
        h = hashlib.sha256(json.dumps(d, sort_keys=True, separators=(",", ":")).encode()).hexdigest()[:12]
        assert embedding_signature() == f"gemini-embedding-001@768#{h}"
        assert collection_name() == f"kb_gemini-embedding-001_768_{h}"

    @pytest.mark.parametrize("field,value", [
        ("model", "other-model"), ("dimensions", 1536), ("input_format", "title-and-chunk-v1"),
        ("text_normalization", "nfkc-v2"), ("query_task_type", "SEMANTIC_SIMILARITY"),
    ])
    def test_every_descriptor_field_changes_the_signature(self, field, value):
        from app.ai_engine.vector_store import collection_name, embedding_descriptor, embedding_signature

        base = embedding_descriptor()
        changed = {**base, field: value}
        assert embedding_signature(changed) != embedding_signature(base)
        assert collection_name(changed) != collection_name(base)

    def test_signature_independent_of_key_order(self):
        from app.ai_engine.vector_store import embedding_descriptor, embedding_signature

        d = embedding_descriptor()
        assert embedding_signature(dict(reversed(list(d.items())))) == embedding_signature(d)


class TestEmbeddingsClient:
    def test_client_is_cached_and_configured(self):
        from app.ai_engine import vector_store

        vector_store._embeddings.clear()
        first = vector_store.get_embeddings()
        assert vector_store.get_embeddings() is first
        assert first.model.endswith("gemini-embedding-001")
        assert first.output_dimensionality == 768
        assert first.task_type is None  # library defaults: RETRIEVAL_DOCUMENT / RETRIEVAL_QUERY
        # The timeout lives on the google-genai client (milliseconds): request_options is unused.
        assert first.client._api_client._http_options.timeout == 60_000
        vector_store._embeddings.clear()


class TestEnsureCollection:
    def _client(self):
        from qdrant_client import QdrantClient

        return QdrantClient(location=":memory:")

    def test_creates_missing_collection_once(self):
        from app.ai_engine.vector_store import ensure_collection

        client = self._client()
        ensure_collection(client, "kb_new", 8)
        assert client.get_collection("kb_new").config.params.vectors.size == 8
        calls = []
        client.collection_exists = lambda name: calls.append(name) or True
        ensure_collection(client, "kb_new", 8)  # memoised for this client
        assert calls == []
        client.close()

    def test_refuses_dimension_mismatch(self):
        from qdrant_client.models import Distance, VectorParams

        from app.ai_engine.vector_store import ensure_collection

        client = self._client()
        client.create_collection("kb_old", vectors_config=VectorParams(size=16, distance=Distance.COSINE))
        with pytest.raises(RuntimeError, match="vector size 16, expected 768"):
            ensure_collection(client, "kb_old", 768)
        client.close()

    def test_missing_payload_indexes_created_on_existing_collection(self):
        """Server mode: indexes missing from an existing collection are created; the
        organization index is a tenant index."""
        from types import SimpleNamespace

        from app.ai_engine.vector_store import PAYLOAD_INDEX_FIELDS, ensure_collection

        schema = {"metadata.document_id": object()}
        info = SimpleNamespace(config=SimpleNamespace(params=SimpleNamespace(vectors=SimpleNamespace(size=768))),
                               payload_schema=schema)
        client = MagicMock()
        client.collection_exists.return_value = True
        client.get_collection.return_value = info
        client.create_payload_index.side_effect = lambda name, field, field_schema, wait: schema.update({field: 1})
        ensure_collection(client, "kb_existing", 768)
        client.create_collection.assert_not_called()
        created = {c.args[1]: c.kwargs["field_schema"] for c in client.create_payload_index.call_args_list}
        assert set(created) == {f"metadata.{f}" for f in PAYLOAD_INDEX_FIELDS} - {"metadata.document_id"}
        org_index = created["metadata.organization_id"]
        assert getattr(org_index, "is_tenant", None) is True


class TestDeleteAcrossCollections:
    def test_delete_vectors_reaches_legacy_collection(self, knowledge_index):
        """Points written before doc 21 sit in ``knowledge_base``; deleting a document still
        removes them (and only that organization's)."""
        from qdrant_client.models import Distance, PointStruct, VectorParams

        from app.services.rag_service import delete_vectors

        client = knowledge_index.client
        client.create_collection("knowledge_base", vectors_config=VectorParams(size=4, distance=Distance.COSINE))
        client.upsert("knowledge_base", points=[
            PointStruct(id=1, vector=[1, 0, 0, 0], payload={"metadata": {"organization_id": "ORG-A", "document_id": "D1"}}),
            PointStruct(id=2, vector=[0, 1, 0, 0], payload={"metadata": {"organization_id": "ORG-B", "document_id": "D1"}}),
        ], wait=True)
        delete_vectors("ORG-A", document_id="D1")
        left = client.scroll("knowledge_base", limit=10)[0]
        assert [p.payload["metadata"]["organization_id"] for p in left] == ["ORG-B"]


class TestLlmText:
    def test_shapes(self):
        from langchain_core.messages import AIMessage

        from app.ai_engine.llm import llm_text

        assert llm_text(AIMessage(content="plain")) == "plain"
        parts = [{"type": "text", "text": "Hello "}, {"type": "thinking", "thinking": "secret"},
                 {"type": "text", "text": "world"}]
        assert llm_text(AIMessage(content=parts)) == "Hello world"
        assert llm_text(None) == ""
        assert llm_text("raw string") == "raw string"

        class Obj:  # not a LangChain message: list content of strings and text blocks
            content = ["a", {"type": "text", "text": "b"}, {"type": "image"}, 3]
        assert llm_text(Obj()) == "ab"

        class Weird:
            @property
            def text(self):
                raise RuntimeError("boom")
        assert llm_text(Weird()) == ""

    def test_no_llm_response_reads_through_content(self):
        """Grep gate (doc 21, stage 2): responses are read through llm_text only."""
        import re
        from pathlib import Path

        root = Path(__file__).parents[1] / "app" / "ai_engine"
        offenders = [f"{p.name}:{i}" for p in root.glob("*.py")
                     for i, line in enumerate(p.read_text().splitlines(), 1)
                     if re.search(r"\.content\b", line)]
        assert offenders == []


class TestRenderAndValidate:
    def test_parse_json_object(self):
        from app.ai_engine.prompts import parse_json_object

        assert parse_json_object('{"a": 1}') == {"a": 1}
        assert parse_json_object('```json\n{"a": 1}\n```') == {"a": 1}
        assert parse_json_object('Sure! {"a": {"b": 2}} hope that helps') == {"a": {"b": 2}}
        assert parse_json_object("no json here") is None
        assert parse_json_object('{"a": ') is None
        assert parse_json_object("") is None

    @pytest.mark.asyncio
    async def test_list_content_is_parsed(self):
        from langchain_core.messages import AIMessage

        from app.ai_engine.prompts import ClassifyOutput, render_and_validate

        llm = MagicMock()
        llm.ainvoke = AsyncMock(return_value=AIMessage(content=[
            {"type": "thinking", "thinking": "x"},
            {"type": "text", "text": '```json\n{"category": "billing", "intent": "refund", "confidence": 0.9}\n```'},
        ]))
        with patch("app.ai_engine.prompts.get_llm", return_value=llm):
            out = await render_and_validate("p", ClassifyOutput, {"category": "general", "intent": "x", "confidence": 0})
        assert out == {"category": "billing", "intent": "refund", "confidence": 0.9}

    @pytest.mark.asyncio
    async def test_unparseable_output_logs_length_not_content(self, caplog):
        import logging

        from langchain_core.messages import AIMessage

        from app.ai_engine.prompts import ClassifyOutput, render_and_validate

        fallback = {"category": "general", "intent": "unknown", "confidence": 0.0}
        llm = MagicMock()
        llm.ainvoke = AsyncMock(return_value=AIMessage(content="SECRET customer text, no json"))
        with patch("app.ai_engine.prompts.get_llm", return_value=llm), caplog.at_level(logging.WARNING):
            out = await render_and_validate("p", ClassifyOutput, fallback, node="classify_ticket")
        assert out == fallback
        records = [r for r in caplog.records if r.getMessage() == "ai.llm.unparseable_output"]
        assert len(records) == 1
        assert records[0].node == "classify_ticket" and records[0].response_length == 29
        assert "SECRET" not in caplog.text

    @pytest.mark.asyncio
    async def test_validated_output_uses_model_dump_without_deprecation(self):
        """Doc 21 follow-up: Pydantic v2 ``model_dump`` replaces the deprecated ``.dict()``."""
        import warnings

        from langchain_core.messages import AIMessage

        from app.ai_engine.prompts import ClassifyOutput, render_and_validate

        llm = MagicMock()
        llm.ainvoke = AsyncMock(return_value=AIMessage(
            content='{"category": "general", "intent": "hello", "confidence": 0.5}'))
        with patch("app.ai_engine.prompts.get_llm", return_value=llm), warnings.catch_warnings():
            warnings.simplefilter("error", DeprecationWarning)
            out = await render_and_validate("p", ClassifyOutput, {})
        assert out == {"category": "general", "intent": "hello", "confidence": 0.5}


class TestSafeRunError:
    """Doc 21 follow-up: a failed AI run always stores a non-empty, safe error."""

    @staticmethod
    def _wrapped_provider_error(code: int, message: str) -> Exception:
        """A google-genai error wrapped like langchain-google-genai wraps it."""
        from google.genai import errors as genai_errors

        cause = genai_errors.ClientError(code, {"error": {"code": code, "message": message}})
        wrapper_cls = type("ChatGoogleGenerativeAIError", (RuntimeError,),
                           {"__module__": "langchain_google_genai.chat_models"})
        wrapped = wrapper_cls(f"Error calling model: {message}")
        wrapped.__cause__ = cause
        return wrapped

    def test_timeouts_are_never_empty(self):
        import asyncio

        import httpx

        from app.services.ai_service import safe_run_error

        msg = "ai_timeout: The AI provider did not respond in time."
        assert str(TimeoutError()) == ""
        assert safe_run_error(TimeoutError()) == msg
        assert safe_run_error(asyncio.TimeoutError()) == msg
        assert safe_run_error(httpx.ReadTimeout("")) == msg
        wrapped = ValueError("wrapper")
        wrapped.__cause__ = httpx.ConnectTimeout("")
        assert safe_run_error(wrapped) == msg

    def test_provider_text_is_never_stored(self):
        from app.services.ai_service import safe_run_error

        quota = self._wrapped_provider_error(429, "You exceeded your current quota, project SECRET-ID")
        assert safe_run_error(quota) == "ai_rate_limited: The AI provider's quota or rate limit was reached."
        bad = self._wrapped_provider_error(400, "API key not valid: SECRET-KEY")
        out = safe_run_error(bad)
        assert out == "ai_provider_error: The AI provider returned an error."
        assert "SECRET" not in out

    def test_connection_errors(self):
        import httpx

        from app.services.ai_service import safe_run_error

        msg = "ai_unavailable: The AI provider could not be reached."
        assert safe_run_error(ConnectionRefusedError()) == msg
        assert safe_run_error(httpx.ConnectError("")) == msg

    def test_other_errors_keep_their_message_or_class_name(self):
        from app.services.ai_service import safe_run_error

        assert safe_run_error(RuntimeError("model error")) == "model error"
        assert safe_run_error(KeyError()) == "ai_run_failed: KeyError"
        assert safe_run_error(RuntimeError("   ")) == "ai_run_failed: RuntimeError"
        assert len(safe_run_error(RuntimeError("x" * 5000))) == 500


@pytest.mark.parametrize("raised, expected", [
    (TimeoutError(), "ai_timeout: The AI provider did not respond in time."),
    (RuntimeError(""), "ai_run_failed: RuntimeError"),
])
def test_failed_ai_run_stores_non_empty_safe_error(client, session_factory, monkeypatch, raised, expected):
    """A run whose graph raised an exception with an empty message used to store ``error=""``."""
    import asyncio

    from app.models.ai import AIRunORM
    from app.services import ai_service

    owner = client.post("/organizations", json={
        "org_name": "Timeout Co", "admin_email": "owner@timeout.example.com", "admin_name": "Owner",
        "password": "Password123!",
    })
    assert owner.status_code == 201, owner.text
    owner = owner.json()
    ticket = client.post("/tickets", json={"title": "Refund", "message": "Can I get a refund?"},
                         headers={"Authorization": f"Bearer {owner['access_token']}"})
    assert ticket.status_code in (200, 201), ticket.text

    class Graph:
        async def ainvoke(self, state):
            raise raised

    monkeypatch.setattr(ai_service, "agent_graph", Graph())

    async def _go():
        async with session_factory() as db:
            db.add(AIRunORM(id="AIR-EMPTY-ERR", ticket_id=ticket.json()["id"],
                            organization_id=owner["organization_id"], status="queued",  # claimed by process_ai_run (doc 24)
                            model_name="gemini-flash-latest"))
            await db.commit()
            out = await ai_service.process_ai_run(db, "AIR-EMPTY-ERR")
            row = await db.get(AIRunORM, "AIR-EMPTY-ERR")
            return out, row.status, row.error

    out, status, error = asyncio.run(_go())
    assert status == "failed" and out["status"] == "failed"
    assert error == out["error"] == expected


def test_llm_has_request_timeout_and_bounded_retries():
    """Doc 21: a stalled Gemini call must not hang an AI run forever."""
    from app.ai_engine.llm import LLM_MAX_ATTEMPTS, get_llm
    from app.core.config import settings

    llm = get_llm()
    assert llm.timeout == settings.LLM_REQUEST_TIMEOUT_SECONDS == 60.0
    assert llm.max_retries == LLM_MAX_ATTEMPTS == 2

