"""Knowledge documents and RAG pipeline (doc 13).

Runs the real HTTP API, the real pipeline and a real in-memory Qdrant
(``knowledge_index`` fixture, deterministic embeddings: a query equal to a
chunk's text scores 1.0). Groups follow spec §12: ingestion, job management,
versioning, deletion, security/isolation, validation/errors, retention.
"""
from __future__ import annotations

import asyncio
import io
import json
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

import pytest
from qdrant_client.models import FieldCondition, Filter, MatchValue, PointStruct
from sqlalchemy import func, select

from app.core import knowledge_policy as kp
from app.db.models import (
    AuditLogORM,
    KnowledgeChunkORM,
    KnowledgeDocumentORM,
    KnowledgeDocumentVersionORM,
    KnowledgeIngestionJobORM,
    OrganizationORM,
    UserORM,
    utc_now,
)
from app.services import knowledge_service as ks
from app.services import rag_service

PW = "Password123!"


# ── helpers ──────────────────────────────────────────────────────────────────

def run(coro):
    return asyncio.run(coro)


def H(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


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
    return signup(client, "Docs Co", "owner@docs.example.com")


@pytest.fixture()
def other(client):
    return signup(client, "Other Co", "owner@other.example.com")


def upload(client, org, content: bytes, name: str = "guide.txt", ctype: str = "text/plain", **params):
    r = client.post("/knowledge/documents/upload", params=params,
                    files={"file": (name, content, ctype)}, headers=org["h"])
    assert r.status_code == 201, r.text
    return r.json()


def ingest(client, org, doc_id, **params):
    return client.post(f"/knowledge/documents/{doc_id}/ingest", params=params, headers=org["h"])


def ingested_doc(client, org, text: str, name: str = "guide.txt", **params) -> dict:
    doc = upload(client, org, text.encode(), name=name, **params)
    r = ingest(client, org, doc["id"])
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "ingested", r.json()
    return r.json()["document"]


def search(client, org, query: str, **body):
    r = client.post("/knowledge/search", json={"query": query, **body}, headers=org["h"])
    assert r.status_code == 200, r.text
    return r.json()["results"]


def replace(client, org, doc_id, content: bytes, name="guide-v2.txt", ctype="text/plain"):
    return client.post(f"/knowledge/documents/{doc_id}/versions",
                       files={"file": (name, content, ctype)}, headers=org["h"])


def points(knowledge_index, **match) -> int:
    flt = Filter(must=[FieldCondition(key=f"metadata.{k}", match=MatchValue(value=v)) for k, v in match.items()])
    return knowledge_index.client.count(knowledge_index.collection, count_filter=flt, exact=True).count


def db_scalar(session_factory, stmt):
    async def _q():
        async with session_factory() as db:
            return (await db.execute(stmt)).scalar()
    return run(_q())


def db_rows(session_factory, stmt):
    async def _q():
        async with session_factory() as db:
            return (await db.execute(stmt)).scalars().all()
    return run(_q())


def db_get(session_factory, model, row_id):
    async def _g():
        async with session_factory() as db:
            return await db.get(model, row_id)
    return run(_g())


def db_update(session_factory, model, row_id, **values):
    async def _u():
        async with session_factory() as db:
            row = await db.get(model, row_id)
            for k, v in values.items():
                setattr(row, k, v)
            await db.commit()
    run(_u())


def with_session(session_factory, fn):
    async def _r():
        async with session_factory() as db:
            return await fn(db)
    return run(_r())


def chunk_count(session_factory, doc_id) -> int:
    return db_scalar(session_factory, select(func.count()).select_from(KnowledgeChunkORM)
                     .where(KnowledgeChunkORM.document_id == doc_id))


def assert_invariant(client, org, session_factory, knowledge_index, doc_id):
    """Spec §2: never ``ingested`` without chunks and vectors of the live index."""
    doc = db_get(session_factory, KnowledgeDocumentORM, doc_id)
    if doc.status != "ingested":
        return
    version = db_get(session_factory, KnowledgeDocumentVersionORM, doc.active_version_id)
    assert version and version.indexed_job_id
    live_chunks = db_scalar(session_factory, select(func.count()).select_from(KnowledgeChunkORM)
                            .where(KnowledgeChunkORM.index_id == version.indexed_job_id))
    assert live_chunks > 0
    assert points(knowledge_index, index_id=version.indexed_job_id) == live_chunks


def make_pdf(kind: str, text: str = "Refund policy") -> bytes:
    """Minimal valid PDFs: a text page, a blank page or an image-only page."""
    if kind == "text":
        content = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode()
        res = b"<< /Font << /F1 5 0 R >> >>"
        obj5 = b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"
    elif kind == "blank":
        content, res = b"", b"<< >>"
        obj5 = b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"
    else:
        content = b"q 100 0 0 100 72 600 cm /Im1 Do Q"
        res = b"<< /XObject << /Im1 5 0 R >> >>"
        img = b"\x00\xff\xff\x00"
        obj5 = (b"<< /Type /XObject /Subtype /Image /Width 2 /Height 2 /ColorSpace /DeviceGray "
                b"/BitsPerComponent 8 /Length %d >>\nstream\n" % len(img)) + img + b"\nendstream"
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources " + res + b" /Contents 4 0 R >>",
        b"<< /Length %d >>\nstream\n" % len(content) + content + b"\nendstream",
        obj5,
    ]
    out = io.BytesIO()
    out.write(b"%PDF-1.4\n")
    offsets = []
    for i, body in enumerate(objs, 1):
        offsets.append(out.tell())
        out.write(b"%d 0 obj\n" % i + body + b"\nendobj\n")
    xref = out.tell()
    out.write(b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1))
    for off in offsets:
        out.write(b"%010d 00000 n \n" % off)
    out.write(b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref))
    return out.getvalue()


class FailingEmbeddings:
    def embed_documents(self, texts):
        raise RuntimeError("provider said: invalid key sk-SECRET-123 at /srv/app")

    def embed_query(self, text):
        raise RuntimeError("provider down")


class QueuedMode(list):
    """Records dispatched job ids; while ``enabled`` jobs stay queued (a broker took them)."""

    enabled = True

    def dispatch(self, job_id, countdown=None):
        if not self.enabled:
            return False  # no broker: the API runs the job inline
        self.append(job_id)
        return True


@pytest.fixture()
def queued_mode():
    """Pretend a Celery broker accepted each job, so it stays queued until a test runs it."""
    mode = QueuedMode()
    with patch("app.services.knowledge_service.dispatch", side_effect=mode.dispatch):
        yield mode


def inline(mode: QueuedMode, fn, *args, **kwargs):
    mode.enabled = False
    try:
        return fn(*args, **kwargs)
    finally:
        mode.enabled = True


EMPTY_MSG = "No searchable text was found in this document. Please upload a text-based document."


# ══════════════════════════════════════════════════════════════════════════════
# Ingestion success rules (§2)
# ══════════════════════════════════════════════════════════════════════════════

def test_successful_ingestion_is_searchable_with_citation(client, org, session_factory, knowledge_index):
    text = "Refunds are issued within fourteen days of a return."
    doc = ingested_doc(client, org, text)
    assert doc["status"] == "ingested" and doc["active_version_id"]
    jobs = client.get(f"/knowledge/documents/{doc['id']}/jobs", headers=org["h"]).json()
    assert jobs[0]["status"] == "completed" and jobs[0]["chunks_created"] == 1
    assert_invariant(client, org, session_factory, knowledge_index, doc["id"])

    [hit] = search(client, org, text)
    assert hit["document_id"] == doc["id"]
    assert hit["version_id"] == doc["active_version_id"]
    assert hit["chunk_id"].startswith(jobs[0]["id"])
    # Doc 21: citations also carry pages (None for text files) and the chunk's offsets.
    assert hit["citation"] == {"document_id": doc["id"], "version_id": doc["active_version_id"],
                               "chunk_id": hit["chunk_id"], "source": hit["source"],
                               "page_start": None, "page_end": None, "char_start": 0, "char_end": len(text)}
    chunks = client.get(f"/knowledge/documents/{doc['id']}/chunks", headers=org["h"]).json()
    assert [c["id"] for c in chunks] == [hit["chunk_id"]]


def test_text_pdf_is_ingested(client, org, session_factory, knowledge_index):
    doc = upload(client, org, make_pdf("text", "Shipping takes three business days"), name="ship.pdf",
                 ctype="application/pdf")
    assert ingest(client, org, doc["id"]).json()["status"] == "ingested"
    assert search(client, org, "Shipping takes three business days")[0]["document_id"] == doc["id"]


@pytest.mark.parametrize("content,name,ctype", [
    (make_pdf("blank"), "blank.pdf", "application/pdf"),
    (make_pdf("image"), "scan.pdf", "application/pdf"),
    (b"   \n\n\t  \n . , ;  \n", "spaces.txt", "text/plain"),
])
def test_no_meaningful_text_is_empty_content(client, org, session_factory, knowledge_index, content, name, ctype):
    doc = upload(client, org, content, name=name, ctype=ctype)
    r = ingest(client, org, doc["id"])
    assert r.status_code == 200
    body = r.json()["document"]
    assert body["status"] == "empty_content"
    assert body["error_code"] == "empty_content" and body["error_message"] == EMPTY_MSG
    assert body["active_version_id"] is None
    assert r.json()["job"]["status"] == "failed" and r.json()["job"]["auto_retries"] == 0
    assert chunk_count(session_factory, doc["id"]) == 0
    assert points(knowledge_index, document_id=doc["id"]) == 0


def test_extraction_failure_is_safe(client, org, session_factory, knowledge_index):
    doc = upload(client, org, b"%PDF-1.4 this is not really a pdf", name="broken.pdf", ctype="application/pdf")
    r = ingest(client, org, doc["id"])
    body = r.json()["document"]
    assert body["status"] == "failed" and body["error_code"] == "extraction_failed"
    assert body["error_message"] == "We couldn't extract content from this document."
    raw = json.dumps(r.json())
    assert "Pdfminer" not in raw and "Traceback" not in raw and "/" + "srv" not in raw


def test_embedding_failure_marks_failed_without_leaking(client, org, session_factory, knowledge_index):
    doc = upload(client, org, b"Password resets expire after one hour.")
    with patch.object(rag_service, "get_embeddings", lambda: FailingEmbeddings()):
        r = ingest(client, org, doc["id"])
    body = r.json()["document"]
    assert body["status"] == "failed" and body["error_code"] == "embedding_unavailable"
    assert body["error_message"] == "Document processing is temporarily unavailable. Please try again."
    jobs = client.get(f"/knowledge/documents/{doc['id']}/jobs", headers=org["h"]).text
    assert "sk-SECRET" not in r.text and "sk-SECRET" not in jobs and "/srv/app" not in jobs
    assert points(knowledge_index, document_id=doc["id"]) == 0
    assert chunk_count(session_factory, doc["id"]) == 0


def test_qdrant_indexing_failure(client, org, session_factory, knowledge_index):
    class BrokenClient:
        def get_collections(self):
            raise ConnectionError("qdrant at 10.0.0.5:6333 refused")

    doc = upload(client, org, b"Invoices are emailed monthly.")
    with patch.object(rag_service, "get_index", lambda: (BrokenClient(), "kb_test")):
        r = ingest(client, org, doc["id"])
    body = r.json()["document"]
    assert body["status"] == "failed" and body["error_code"] == "indexing_unavailable"
    assert body["error_message"] == "Search indexing is temporarily unavailable."
    assert "10.0.0.5" not in r.text
    assert chunk_count(session_factory, doc["id"]) == 0
    assert_invariant(client, org, session_factory, knowledge_index, doc["id"])


def test_missing_stored_file_fails_safely(client, org, session_factory):
    doc = upload(client, org, b"Some text that will vanish.")
    version = db_get(session_factory, KnowledgeDocumentVersionORM, doc["latest_version"]["id"])
    Path(version.storage_path).unlink()
    body = ingest(client, org, doc["id"]).json()["document"]
    assert body["status"] == "failed" and body["error_code"] == "extraction_failed"
    assert version.storage_path not in json.dumps(body)


# ══════════════════════════════════════════════════════════════════════════════
# Job management (§3)
# ══════════════════════════════════════════════════════════════════════════════

def test_duplicate_ingestion_request_returns_existing_job(client, org, session_factory, queued_mode):
    doc = upload(client, org, b"Queued content for duplicates.")
    first = ingest(client, org, doc["id"]).json()
    assert first["task_queued"] is True and first["job"]["status"] == "queued"
    assert first["status"] == "processing"
    second = ingest(client, org, doc["id"]).json()
    third = client.post(f"/knowledge/documents/{doc['id']}/retry", headers=org["h"]).json()
    assert second["job_id"] == first["job_id"] == third["job_id"]
    assert second["already_active"] is True
    assert queued_mode == [first["job_id"]]  # one Celery message, not three
    n = db_scalar(session_factory, select(func.count()).select_from(KnowledgeIngestionJobORM)
                  .where(KnowledgeIngestionJobORM.document_id == doc["id"]))
    assert n == 1


def test_second_job_request_returns_the_active_job(client, org, session_factory):
    """Sequential check of start_job; real concurrency is in test_auth_postgres_concurrency.py."""
    doc = upload(client, org, b"Concurrent ingestion content.")

    async def start(db):
        d = await ks.lock_document(db, doc["id"], org["organization_id"])
        v = await ks.latest_version(db, d.id)
        job, created = await ks.start_job(db, doc=d, version=v, kind="ingest")
        await db.commit()
        return job.id, created

    first = with_session(session_factory, start)
    second = with_session(session_factory, start)
    assert first[1] is True and second == (first[0], False)


def test_partial_unique_index_rejects_second_active_job(session_factory, client, org):
    from sqlalchemy.exc import IntegrityError

    doc = upload(client, org, b"Unique index content.")
    vid = doc["latest_version"]["id"]

    async def insert_two(db):
        for _ in range(2):
            db.add(KnowledgeIngestionJobORM(organization_id=org["organization_id"], document_id=doc["id"],
                                            version_id=vid, status="queued"))
        await db.commit()

    with pytest.raises(IntegrityError):
        with_session(session_factory, insert_two)


def test_worker_claim_runs_a_job_once(client, org, session_factory, queued_mode):
    doc = upload(client, org, b"Claim me exactly once please.")
    job_id = ingest(client, org, doc["id"]).json()["job_id"]
    first = with_session(session_factory, lambda db: ks.run_ingestion_job(db, job_id))
    second = with_session(session_factory, lambda db: ks.run_ingestion_job(db, job_id))
    assert first.status == "completed" and second.status == "skipped"


def test_permanent_failure_not_retryable(client, org):
    doc = upload(client, org, make_pdf("blank"), name="blank.pdf", ctype="application/pdf")
    ingest(client, org, doc["id"])
    for path in (f"/knowledge/documents/{doc['id']}/retry", f"/knowledge/documents/{doc['id']}/ingest"):
        r = client.post(path, headers=org["h"])
        assert r.status_code == 409 and code(r) == "not_retryable"
        assert "Upload a new version" in r.json()["detail"]["message"]


def test_manual_retry_after_transient_failure(client, org, session_factory, knowledge_index):
    text = "Transient failure then success."
    doc = upload(client, org, text.encode())
    with patch.object(rag_service, "get_embeddings", lambda: FailingEmbeddings()):
        assert ingest(client, org, doc["id"]).json()["status"] == "failed"
    r = client.post(f"/knowledge/documents/{doc['id']}/retry", headers=org["h"])
    assert r.status_code == 200 and r.json()["status"] == "ingested"
    assert len(client.get(f"/knowledge/documents/{doc['id']}/jobs", headers=org["h"]).json()) == 2
    assert search(client, org, text)[0]["document_id"] == doc["id"]


def test_nothing_to_retry_when_ingested(client, org):
    doc = ingested_doc(client, org, "Already fine content.")
    r = client.post(f"/knowledge/documents/{doc['id']}/retry", headers=org["h"])
    assert r.status_code == 409 and code(r) == "nothing_to_retry"


def test_automatic_retries_max_three_with_exponential_backoff(client, org, session_factory, queued_mode):
    doc = upload(client, org, b"Automatic retry content.")
    job_id = ingest(client, org, doc["id"]).json()["job_id"]
    outcomes = []
    with patch.object(rag_service, "get_embeddings", lambda: FailingEmbeddings()):
        for _ in range(5):
            outcomes.append(with_session(session_factory, lambda db: ks.run_ingestion_job(db, job_id)))
    assert [o.status for o in outcomes] == ["retrying", "retrying", "retrying", "failed", "skipped"]
    assert [o.retry_in for o in outcomes[:3]] == [30, 60, 120]
    job = db_get(session_factory, KnowledgeIngestionJobORM, job_id)
    assert job.attempts == 4 and job.auto_retries == 3 and job.status == "failed"
    assert job.error_code == "embedding_unavailable"


def test_permanent_failure_is_not_retried_automatically(client, org, session_factory, queued_mode):
    doc = upload(client, org, make_pdf("image"), name="scan.pdf", ctype="application/pdf")
    job_id = ingest(client, org, doc["id"]).json()["job_id"]
    outcome = with_session(session_factory, lambda db: ks.run_ingestion_job(db, job_id))
    assert outcome.status == "failed" and outcome.retry_in is None and outcome.error_code == "empty_content"


def test_cancel_queued_job(client, org, session_factory, knowledge_index, queued_mode):
    doc = upload(client, org, b"Cancel me while queued.")
    job_id = ingest(client, org, doc["id"]).json()["job_id"]
    url = f"/knowledge/documents/{doc['id']}/jobs/{job_id}/cancel"
    r = client.post(url, headers=org["h"])
    assert r.status_code == 200 and r.json()["status"] == "canceled"
    again = client.post(url, headers=org["h"])  # idempotent
    assert again.status_code == 200 and again.json()["status"] == "canceled"
    assert with_session(session_factory, lambda db: ks.run_ingestion_job(db, job_id)).status == "skipped"
    d = client.get(f"/knowledge/documents/{doc['id']}", headers=org["h"]).json()
    assert d["status"] == "pending" and d["latest_version"]["status"] == "canceled"
    assert points(knowledge_index, document_id=doc["id"]) == 0
    # Canceled work can be retried.
    r = inline(queued_mode, client.post, f"/knowledge/documents/{doc['id']}/retry", headers=org["h"])
    assert r.json()["status"] == "ingested"


def _cancel_during_indexing(session_factory, org_id, doc_id, job_id):
    """Patch upsert_points so a cancel arrives while vectors are being written (doc 21: the job
    upserts batch by batch and checks for cancellation between batches)."""
    loop_box = {}
    original = rag_service.upsert_points

    async def cancel():
        async with session_factory() as db:
            doc = await ks.lock_document(db, doc_id, org_id)
            await ks.cancel_job(db, doc=doc, job_id=job_id)
            await db.commit()

    def slow_index(chunks, vectors):
        original(chunks, vectors)  # vectors are written...
        asyncio.run_coroutine_threadsafe(cancel(), loop_box["loop"]).result(timeout=10)  # ...then cancel

    async def run_job():
        loop_box["loop"] = asyncio.get_running_loop()
        async with session_factory() as db:
            return await ks.run_ingestion_job(db, job_id)

    with patch.object(rag_service, "upsert_points", slow_index):
        return run(run_job())


def test_running_job_cooperative_cancel_publishes_nothing(client, org, session_factory, knowledge_index, queued_mode):
    text = "Cancel me while running."
    doc = upload(client, org, text.encode())
    job_id = ingest(client, org, doc["id"]).json()["job_id"]
    outcome = _cancel_during_indexing(session_factory, org["organization_id"], doc["id"], job_id)
    assert outcome.status == "canceled"
    assert db_get(session_factory, KnowledgeIngestionJobORM, job_id).status == "canceled"
    assert points(knowledge_index, document_id=doc["id"]) == 0  # partial vectors removed
    assert chunk_count(session_factory, doc["id"]) == 0
    assert search(client, org, text) == []
    assert client.get(f"/knowledge/documents/{doc['id']}", headers=org["h"]).json()["active_version_id"] is None


def test_finished_job_cannot_be_canceled(client, org):
    doc = ingested_doc(client, org, "Finished job content.")
    job_id = client.get(f"/knowledge/documents/{doc['id']}/jobs", headers=org["h"]).json()[0]["id"]
    r = client.post(f"/knowledge/documents/{doc['id']}/jobs/{job_id}/cancel", headers=org["h"])
    assert r.status_code == 409 and code(r) == "job_not_cancelable"


def test_stale_processing_job_is_reaped(client, org, session_factory, queued_mode):
    doc = upload(client, org, b"Worker died during this one.")
    job_id = ingest(client, org, doc["id"]).json()["job_id"]
    db_update(session_factory, KnowledgeIngestionJobORM, job_id, status="processing",
              started_at=utc_now() - timedelta(hours=1))
    res = with_session(session_factory, lambda db: ks.reap_stale_jobs(db))
    assert res["timed_out"] == 1
    job = db_get(session_factory, KnowledgeIngestionJobORM, job_id)
    assert job.status == "queued" and job.error_code == "processing_timeout" and job.auto_retries == 1


# ══════════════════════════════════════════════════════════════════════════════
# Versioning and re-indexing (§4)
# ══════════════════════════════════════════════════════════════════════════════

V1 = "Version one says refunds take fourteen days."
V2 = "Version two says refunds take seven days."


def test_replacement_switches_active_version_and_cleans_old_index(client, org, session_factory, knowledge_index):
    doc = ingested_doc(client, org, V1)
    v1 = doc["active_version_id"]
    v1_index = db_get(session_factory, KnowledgeDocumentVersionORM, v1).indexed_job_id
    r = replace(client, org, doc["id"], V2.encode())
    assert r.status_code == 202, r.text
    body = r.json()
    v2 = body["version"]["id"]
    assert body["document"]["active_version_id"] == v2 and body["version"]["version_number"] == 2
    assert [h["version_id"] for h in search(client, org, V2)] == [v2]
    assert search(client, org, V1) == []
    assert points(knowledge_index, index_id=v1_index) == 0
    assert db_scalar(session_factory, select(func.count()).select_from(KnowledgeChunkORM)
                     .where(KnowledgeChunkORM.version_id == v1)) == 0
    versions = {v["id"]: v for v in client.get(f"/knowledge/documents/{doc['id']}/versions", headers=org["h"]).json()}
    assert versions[v1]["status"] == "superseded" and versions[v1]["file_available"] is True
    assert versions[v2]["is_active"] and versions[v2]["status"] == "ingested"
    retain = db_get(session_factory, KnowledgeDocumentVersionORM, v1).retain_until
    assert timedelta(days=29.9) < retain - utc_now() <= timedelta(days=30)
    assert_invariant(client, org, session_factory, knowledge_index, doc["id"])


def test_previous_version_searchable_while_replacement_processes(client, org, session_factory, queued_mode):
    doc = inline(queued_mode, ingested_doc, client, org, V1)
    r = replace(client, org, doc["id"], V2.encode())
    assert r.status_code == 202 and r.json()["task_queued"] is True
    d = r.json()["document"]
    assert d["status"] == "ingested" and d["active_version_id"] == doc["active_version_id"]
    assert d["latest_version"]["status"] == "processing"
    assert search(client, org, V1)[0]["version_id"] == doc["active_version_id"]
    # A second replacement while one is processing is refused.
    again = replace(client, org, doc["id"], b"Third content.")
    assert again.status_code == 409 and code(again) == "processing_in_progress"
    # The worker publishes; the switch is complete.
    with_session(session_factory, lambda db: ks.run_ingestion_job(db, r.json()["job"]["id"]))
    assert search(client, org, V1) == []
    assert search(client, org, V2)[0]["version_id"] == r.json()["version"]["id"]


@pytest.mark.parametrize("failure", ["empty", "embedding"])
def test_failed_replacement_keeps_previous_version_active(client, org, session_factory, knowledge_index, failure):
    doc = ingested_doc(client, org, V1)
    if failure == "empty":
        r = replace(client, org, doc["id"], b"  \n  ")
    else:
        with patch.object(rag_service, "get_embeddings", lambda: FailingEmbeddings()):
            r = replace(client, org, doc["id"], V2.encode())
    d = client.get(f"/knowledge/documents/{doc['id']}", headers=org["h"]).json()
    assert d["status"] == "ingested" and d["active_version_id"] == doc["active_version_id"]
    assert d["latest_version"]["status"] in ("empty_content", "failed")
    assert d["latest_version"]["error_message"]
    assert search(client, org, V1)[0]["version_id"] == doc["active_version_id"]
    assert search(client, org, V2) == []
    assert_invariant(client, org, session_factory, knowledge_index, doc["id"])


def test_identical_replacement_is_refused(client, org):
    doc = ingested_doc(client, org, V1)
    r = replace(client, org, doc["id"], V1.encode())
    assert r.status_code == 409 and code(r) == "identical_content"


def test_stale_vectors_never_searchable_even_if_cleanup_fails(client, org, session_factory, knowledge_index):
    doc = ingested_doc(client, org, V1)
    v1_index = db_get(session_factory, KnowledgeDocumentVersionORM, doc["active_version_id"]).indexed_job_id
    original = rag_service.delete_vectors

    def v1_cleanup_fails(organization_id, *, document_id=None, index_id=None):
        # Only the superseded build's cleanup fails; the new build's pre-index purge (doc 21)
        # must succeed, otherwise the new build is never published.
        if index_id == v1_index:
            raise ConnectionError("qdrant down")
        return original(organization_id, document_id=document_id, index_id=index_id)

    with patch.object(rag_service, "delete_vectors", side_effect=v1_cleanup_fails):
        assert replace(client, org, doc["id"], V2.encode()).status_code == 202
    assert points(knowledge_index, index_id=v1_index) == 1  # cleanup failed, vectors remain...
    assert search(client, org, V1) == []                   # ...but are never searchable
    res = with_session(session_factory, lambda db: ks.purge_stale_indexes(db))
    assert res["purged"] >= 1
    assert points(knowledge_index, index_id=v1_index) == 0


def test_reindex_builds_new_index_without_new_version(client, org, session_factory, knowledge_index):
    doc = ingested_doc(client, org, V1)
    old_index = db_get(session_factory, KnowledgeDocumentVersionORM, doc["active_version_id"]).indexed_job_id
    r = client.post(f"/knowledge/documents/{doc['id']}/reindex", headers=org["h"])
    assert r.status_code == 200 and r.json()["job"]["kind"] == "reindex"
    version = db_get(session_factory, KnowledgeDocumentVersionORM, doc["active_version_id"])
    assert version.indexed_job_id == r.json()["job_id"] != old_index
    assert len(client.get(f"/knowledge/documents/{doc['id']}/versions", headers=org["h"]).json()) == 1
    assert points(knowledge_index, index_id=old_index) == 0
    assert search(client, org, V1)[0]["version_id"] == doc["active_version_id"]
    # Legacy force=true on /ingest is the same operation.
    assert ingest(client, org, doc["id"], force="true").json()["job"]["kind"] == "reindex"


def test_failed_reindex_preserves_working_index(client, org, session_factory, knowledge_index):
    doc = ingested_doc(client, org, V1)
    old_index = db_get(session_factory, KnowledgeDocumentVersionORM, doc["active_version_id"]).indexed_job_id
    with patch.object(rag_service, "get_embeddings", lambda: FailingEmbeddings()):
        r = client.post(f"/knowledge/documents/{doc['id']}/reindex", headers=org["h"])
    assert r.json()["job"]["status"] == "failed"
    assert r.json()["status"] == "ingested"
    assert db_get(session_factory, KnowledgeDocumentVersionORM, doc["active_version_id"]).indexed_job_id == old_index
    assert search(client, org, V1)[0]["version_id"] == doc["active_version_id"]
    # Retrying the failed re-index works.
    retry = client.post(f"/knowledge/documents/{doc['id']}/retry", headers=org["h"])
    assert retry.json()["job"]["kind"] == "reindex" and retry.json()["job"]["status"] == "completed"


def test_canceled_reindex_keeps_index(client, org, session_factory, knowledge_index, queued_mode):
    doc = inline(queued_mode, ingested_doc, client, org, V1)
    job_id = client.post(f"/knowledge/documents/{doc['id']}/reindex", headers=org["h"]).json()["job_id"]
    outcome = _cancel_during_indexing(session_factory, org["organization_id"], doc["id"], job_id)
    assert outcome.status == "canceled"
    assert points(knowledge_index, index_id=job_id) == 0
    assert search(client, org, V1)[0]["version_id"] == doc["active_version_id"]


def test_citations_keep_version_identity_after_replacement(client, org, session_factory):
    doc = ingested_doc(client, org, V1)
    [old_hit] = search(client, org, V1)
    assert replace(client, org, doc["id"], V2.encode()).status_code == 202
    versions = {v["id"]: v for v in client.get(f"/knowledge/documents/{doc['id']}/versions", headers=org["h"]).json()}
    # The old citation still resolves to its version's metadata.
    cited = versions[old_hit["citation"]["version_id"]]
    assert cited["version_number"] == 1 and cited["status"] == "superseded"
    assert search(client, org, V2)[0]["citation"]["version_id"] != old_hit["citation"]["version_id"]


def test_ai_draft_records_document_version_and_chunk(client, org, session_factory):
    """Drafts keep full references (document, version, chunk), not only chunk ids."""
    from app.services.tool_service import _handler_draft_customer_reply

    text = "Damaged items can be returned for a full refund."
    doc = ingested_doc(client, org, text)
    t = client.post("/tickets", json={"title": "Damaged parcel", "message": "Box arrived broken"}, headers=org["h"])
    assert t.status_code == 201
    real_search = rag_service.search_knowledge

    async def search_exact(query, **kw):  # deterministic embeddings need the exact text
        return await real_search(text, **kw)

    async def draft(db):
        return await _handler_draft_customer_reply(db, {"ticket_id": t.json()["id"],
                                                        "organization_id": org["organization_id"]})

    with patch.object(rag_service, "search_knowledge", search_exact):
        out = with_session(session_factory, draft)
    [ref] = out["references"]
    assert ref["document_id"] == doc["id"] and ref["version_id"] == doc["active_version_id"]
    assert out["citations"] == [ref["chunk_id"]]


# ══════════════════════════════════════════════════════════════════════════════
# Deletion and storage cleanup (§5)
# ══════════════════════════════════════════════════════════════════════════════

def test_delete_removes_vectors_chunks_and_files(client, org, session_factory, knowledge_index):
    text = "Delete this document entirely."
    doc = ingested_doc(client, org, text)
    path = db_get(session_factory, KnowledgeDocumentVersionORM, doc["active_version_id"]).storage_path
    assert Path(path).exists()
    r = client.delete(f"/knowledge/documents/{doc['id']}", headers=org["h"])
    assert r.status_code == 204
    assert points(knowledge_index, document_id=doc["id"]) == 0
    assert chunk_count(session_factory, doc["id"]) == 0
    assert not Path(path).exists()
    assert client.get(f"/knowledge/documents/{doc['id']}", headers=org["h"]).status_code == 404
    assert doc["id"] not in [d["id"] for d in client.get("/knowledge/documents", headers=org["h"]).json()]
    row = db_get(session_factory, KnowledgeDocumentORM, doc["id"])
    assert row.status == "deleted" and row.deleted_at and row.checksum is None and row.storage_path is None
    actions = db_rows(session_factory, select(AuditLogORM.action).where(AuditLogORM.resource_id == doc["id"]))
    assert {"knowledge.document_deletion_requested", "knowledge.document_deleted"} <= set(actions)
    # Deleting again is a no-op; the same file can be uploaded again.
    assert client.delete(f"/knowledge/documents/{doc['id']}", headers=org["h"]).status_code == 204
    upload(client, org, text.encode())


def test_qdrant_delete_failure_keeps_deleting_then_retry(client, org, session_factory, knowledge_index):
    text = "Qdrant will fail during this deletion."
    doc = ingested_doc(client, org, text)
    path = db_get(session_factory, KnowledgeDocumentVersionORM, doc["active_version_id"]).storage_path
    with patch.object(rag_service, "delete_vectors", side_effect=ConnectionError("qdrant 10.1.2.3 down")):
        r = client.delete(f"/knowledge/documents/{doc['id']}", headers=org["h"])
    assert r.status_code == 202 and r.json()["status"] == "deleting"
    assert "10.1.2.3" not in r.text
    row = db_get(session_factory, KnowledgeDocumentORM, doc["id"])
    assert row.status == "deleting" and row.cleanup_error_code == "index_cleanup_failed" and row.cleanup_attempts == 1
    assert Path(path).exists()                          # nothing half-deleted
    assert search(client, org, text) == []              # but never searchable again
    listed = client.get("/knowledge/documents", headers=org["h"]).json()
    assert [d["status"] for d in listed if d["id"] == doc["id"]] == ["deleting"]
    # Retry (maintenance) succeeds.
    db_update(session_factory, KnowledgeDocumentORM, doc["id"], next_cleanup_at=utc_now() - timedelta(seconds=1))
    res = with_session(session_factory, lambda db: ks.retry_due_cleanups(db))
    assert res["deleted"] == 1
    assert db_get(session_factory, KnowledgeDocumentORM, doc["id"]).status == "deleted"
    assert points(knowledge_index, document_id=doc["id"]) == 0 and not Path(path).exists()


def test_file_storage_failure_keeps_deleting_then_retry(client, org, session_factory, knowledge_index):
    doc = ingested_doc(client, org, "Storage will fail during this deletion.")
    with patch("app.services.storage_service.delete_document_object_strict", side_effect=PermissionError("denied /srv")):
        r = client.delete(f"/knowledge/documents/{doc['id']}", headers=org["h"])
    assert r.status_code == 202 and "/srv" not in r.text
    row = db_get(session_factory, KnowledgeDocumentORM, doc["id"])
    assert row.status == "deleting" and row.cleanup_error_code == "storage_cleanup_failed"
    # A repeated DELETE is a safe retry.
    assert client.delete(f"/knowledge/documents/{doc['id']}", headers=org["h"]).status_code == 204


def test_cleanup_is_idempotent(client, org, session_factory):
    doc = ingested_doc(client, org, "Clean me up twice.")
    assert client.delete(f"/knowledge/documents/{doc['id']}", headers=org["h"]).status_code == 204
    for _ in range(2):
        assert with_session(session_factory, lambda db: ks.cleanup_document(db, doc["id"])) == "deleted"


def test_deleting_cancels_queued_jobs(client, org, session_factory, queued_mode):
    doc = upload(client, org, b"Queued then deleted.")
    job_id = ingest(client, org, doc["id"]).json()["job_id"]
    assert client.delete(f"/knowledge/documents/{doc['id']}", headers=org["h"]).status_code == 204
    assert db_get(session_factory, KnowledgeIngestionJobORM, job_id) is None  # job rows removed with the document
    assert with_session(session_factory, lambda db: ks.run_ingestion_job(db, job_id)).status == "missing"


def test_delete_waits_for_running_job(client, org, session_factory, knowledge_index, queued_mode):
    doc = inline(queued_mode, ingested_doc, client, org, "Being re-indexed while deleted.")
    job_id = client.post(f"/knowledge/documents/{doc['id']}/reindex", headers=org["h"]).json()["job_id"]
    db_update(session_factory, KnowledgeIngestionJobORM, job_id, status="processing", started_at=utc_now())
    r = client.delete(f"/knowledge/documents/{doc['id']}", headers=org["h"])
    assert r.status_code == 202
    assert db_get(session_factory, KnowledgeDocumentORM, doc["id"]).cleanup_error_code == "waiting_for_ingestion"
    assert db_get(session_factory, KnowledgeIngestionJobORM, job_id).cancel_requested_at is not None
    # When the worker stops, it finishes the deletion itself.
    db_update(session_factory, KnowledgeIngestionJobORM, job_id, status="queued")
    assert with_session(session_factory, lambda db: ks.run_ingestion_job(db, job_id)).status == "canceled"
    assert db_get(session_factory, KnowledgeDocumentORM, doc["id"]).status == "deleted"


def test_delete_source_deletes_its_documents(client, org, session_factory):
    src = client.post("/knowledge/sources", json={"name": "Help Center"}, headers=org["h"]).json()
    doc = upload(client, org, b"Source scoped doc.", source_id=src["id"])
    assert client.delete(f"/knowledge/sources/{src['id']}", headers=org["h"]).status_code == 204
    assert db_get(session_factory, KnowledgeDocumentORM, doc["id"]).status == "deleted"
    assert src["id"] not in [s["id"] for s in client.get("/knowledge/sources", headers=org["h"]).json()]
    # The name is free again.
    assert client.post("/knowledge/sources", json={"name": "Help Center"}, headers=org["h"]).status_code == 201


# ══════════════════════════════════════════════════════════════════════════════
# Permissions, security and tenant isolation (§7, §10)
# ══════════════════════════════════════════════════════════════════════════════

def test_cross_organization_access_is_denied(client, org, other, session_factory, knowledge_index):
    text = "Org A confidential pricing."
    doc = ingested_doc(client, org, text)
    job_id = client.get(f"/knowledge/documents/{doc['id']}/jobs", headers=org["h"]).json()[0]["id"]
    b = other["h"]
    base = f"/knowledge/documents/{doc['id']}"
    for method, url in (("get", base), ("get", f"{base}/versions"), ("get", f"{base}/jobs"),
                        ("get", f"{base}/chunks"), ("post", f"{base}/ingest"), ("post", f"{base}/reindex"),
                        ("post", f"{base}/retry"), ("post", f"{base}/jobs/{job_id}/cancel"), ("delete", base)):
        assert getattr(client, method)(url, headers=b).status_code == 404, (method, url)
    assert replace(client, other, doc["id"], b"hijack").status_code == 404
    assert client.get("/knowledge/documents", headers=b).json() == []
    assert search(client, other, text) == []
    # A client-supplied organization id is ignored.
    assert search(client, other, text, organization_id=org["organization_id"]) == []
    assert points(knowledge_index, document_id=doc["id"]) == 1
    assert search(client, org, text)[0]["document_id"] == doc["id"]


def test_duplicate_check_is_per_organization(client, org, other):
    upload(client, org, b"Same bytes everywhere.")
    upload(client, other, b"Same bytes everywhere.")  # no leak, no conflict
    r = client.post("/knowledge/documents/upload", files={"file": ("x.txt", b"Same bytes everywhere.", "text/plain")},
                    headers=other["h"])
    assert r.status_code == 409 and code(r) == "duplicate_document"
    assert r.json()["detail"]["existing_document_id"] in [d["id"] for d in client.get("/knowledge/documents", headers=other["h"]).json()]


def test_vector_delete_is_tenant_scoped(client, org, other, knowledge_index):
    doc = ingested_doc(client, org, "Tenant scoped vectors.")
    rag_service.delete_vectors(other["organization_id"], document_id=doc["id"])
    assert points(knowledge_index, document_id=doc["id"]) == 1
    with pytest.raises(ValueError):
        rag_service.delete_vectors("", document_id=doc["id"])
    with pytest.raises(ValueError):
        rag_service.delete_vectors(org["organization_id"])


def test_search_filter_always_scopes_org_and_live_index(client, org, knowledge_index):
    doc = ingested_doc(client, org, "Filter inspection text.")
    seen = {}
    real = knowledge_index.client.query_points

    def spy(*args, **kw):
        seen["filter"] = kw["query_filter"]
        return real(*args, **kw)

    with patch.object(knowledge_index.client, "query_points", spy):
        search(client, org, "Filter inspection text.")
    flt = seen["filter"]
    assert any(c.key == "metadata.organization_id" and c.match.value == org["organization_id"] for c in flt.must)
    # Doc 21: only current-signature live builds are searched (no legacy ``should`` branch).
    assert any(getattr(c, "key", None) == "metadata.index_id" for c in flt.must)


def test_viewer_is_read_only(client, org, session_factory):
    doc = ingested_doc(client, org, "Viewer can read this.")

    async def add_viewer(db):
        db.add(UserORM(id="USR-VIEWKB", organization_id=org["organization_id"], name="V",
                       email="viewer@docs.example.com", role="viewer"))
        await db.commit()

    with_session(session_factory, add_viewer)
    tok = client.post("/auth/token", json={"user_id": "USR-VIEWKB", "organization_id": org["organization_id"],
                                           "role": "viewer"}).json()["access_token"]
    v = H(tok)
    base = f"/knowledge/documents/{doc['id']}"
    assert client.get("/knowledge/documents", headers=v).status_code == 200
    assert client.get(f"{base}/versions", headers=v).status_code == 200
    assert client.post("/knowledge/search", json={"query": "Viewer can read this."}, headers=v).status_code == 200
    denied = [
        client.post("/knowledge/documents/upload", files={"file": ("a.txt", b"x y z", "text/plain")}, headers=v),
        client.post(f"{base}/versions", files={"file": ("a.txt", b"x y z", "text/plain")}, headers=v),
        client.post(f"{base}/ingest", headers=v),
        client.post(f"{base}/reindex", headers=v),
        client.post(f"{base}/retry", headers=v),
        client.post(f"{base}/jobs/ING-X/cancel", headers=v),
        client.delete(base, headers=v),
        client.post("/knowledge/sources", json={"name": "N"}, headers=v),
    ]
    assert [r.status_code for r in denied] == [403] * len(denied)


def test_api_key_scopes_for_knowledge(client, org, knowledge_index):
    text = "API visible knowledge."
    ingested_doc(client, org, text)
    ingested_doc(client, org, "Test environment knowledge.", name="t.txt", environment="test")

    def key(scopes, env="production"):
        r = client.post("/api-keys", json={"name": f"k{len(scopes)}{env}", "environment": env, "scopes": scopes},
                        headers=org["h"])
        assert r.status_code == 201, r.text
        return {"X-API-Key": r.json()["key"]}

    reader = key(["knowledge:read"])
    r = client.post("/v1/knowledge/search", json={"query": text}, headers=reader)
    assert r.status_code == 200 and r.json()["results"][0]["version_id"]
    listed = client.get("/v1/knowledge/documents", headers=reader).json()
    assert [d["environment"] for d in listed] == ["production"]
    test_reader = key(["knowledge:read"], env="test")
    assert client.post("/v1/knowledge/search", json={"query": text}, headers=test_reader).json()["results"] == []
    tickets_only = key(["tickets:read"])
    assert client.post("/v1/knowledge/search", json={"query": text}, headers=tickets_only).status_code == 403
    # knowledge:write is not grantable and no external write endpoint exists.
    w = client.post("/api-keys", json={"name": "w", "scopes": ["knowledge:write"]}, headers=org["h"])
    assert w.status_code == 422
    assert client.post("/v1/knowledge/documents", headers=reader).status_code in (404, 405)


def test_suspended_organization_cannot_process_or_search(client, org, session_factory, knowledge_index, queued_mode):
    text = "Suspended org content."
    inline(queued_mode, ingested_doc, client, org, text)
    pending = upload(client, org, b"Queued before suspension.")
    job_id = ingest(client, org, pending["id"]).json()["job_id"]

    async def suspend(db):
        from app.services.platform_admin_service import suspend_company
        await suspend_company(db, company_id=org["organization_id"], reason="closure", actor_admin_id="PADM-1")

    with_session(session_factory, suspend)
    job = db_get(session_factory, KnowledgeIngestionJobORM, job_id)
    assert job.status == "canceled" and job.error_code == "organization_inactive"
    results = with_session(session_factory, lambda db: rag_service.search_knowledge(
        text, organization_id=org["organization_id"], db=db))
    assert results == []


# ══════════════════════════════════════════════════════════════════════════════
# Validation and safe errors (§6, §8, §9)
# ══════════════════════════════════════════════════════════════════════════════

def test_source_type_validation(client, org):
    def create(t):
        return client.post("/knowledge/sources", json={"name": f"S-{t}", "source_type": t}, headers=org["h"])

    assert create("website").status_code == 422 and code(create("api")) == "source_type_not_available"
    assert code(create("ftp")) == "invalid_source_type"
    legacy = create("manual_upload")
    assert legacy.status_code == 201 and legacy.json()["source_type"] == "file_upload"
    assert create("file_upload").status_code == 201


@pytest.mark.parametrize("path,headers_kind", [("/knowledge/search", "portal"), ("/v1/knowledge/search", "key")])
def test_query_and_top_k_validation(client, org, path, headers_kind):
    if headers_kind == "portal":
        h = org["h"]
    else:
        h = {"X-API-Key": client.post("/api-keys", json={"name": "q", "scopes": ["knowledge:read"]},
                                      headers=org["h"]).json()["key"]}
    bad = [{"query": ""}, {"query": "   "}, {"query": "x" * 2001},
           {"query": "ok", "top_k": 0}, {"query": "ok", "top_k": 21}, {"query": "ok", "top_k": "abc"}]
    for body in bad:
        assert client.post(path, json=body, headers=h).status_code == 422, body
    for body in ({"query": "x" * 2000}, {"query": "  padded  ", "top_k": 20}, {"query": "ok", "top_k": 1}):
        assert client.post(path, json=body, headers=h).status_code == 200, body


def test_search_defaults_and_service_validation(client, org):
    assert kp.TOP_K_DEFAULT == 5
    for bad in (0, 21, True, "5x", None):
        with pytest.raises(ValueError):
            kp.validate_top_k(bad)
    with pytest.raises(ValueError):
        kp.validate_query(" " * 3)
    assert kp.validate_query("  hello ") == "hello"


def test_unknown_source_filter_is_404(client, org, other):
    src = client.post("/knowledge/sources", json={"name": "Mine"}, headers=org["h"]).json()
    r = client.post("/knowledge/search", json={"query": "x", "source_id": src["id"]}, headers=other["h"])
    assert r.status_code == 404
    assert client.post("/knowledge/search", json={"query": "x", "source_id": "bad id!"}, headers=org["h"]).status_code == 422


def test_result_text_is_capped(client, org, knowledge_index, session_factory):
    doc = ingested_doc(client, org, "Long chunk anchor text.")
    version = db_get(session_factory, KnowledgeDocumentVersionORM, doc["active_version_id"])
    long_text = "A" * 6000
    query = "long chunk query"
    meta = {"chunk_id": "long", "document_id": doc["id"], "version_id": version.id, "index_id": version.indexed_job_id,
            "organization_id": org["organization_id"], "environment": "production", "source": "s"}
    vec = knowledge_index.embeddings.embed_documents([query])[0]  # the query matches; the payload is long
    knowledge_index.client.upsert(knowledge_index.collection, points=[PointStruct(
        id=rag_service.point_id("long"), vector=vec, payload={"page_content": long_text, "metadata": meta})])
    [hit] = [h for h in search(client, org, query) if h["chunk_id"] == "long"]
    assert len(hit["content"]) == kp.RESULT_MAX_CHARS


def test_upload_errors_are_safe_and_coded(client, org):
    r = client.post("/knowledge/documents/upload", files={"file": ("x.exe", b"MZ", "application/octet-stream")},
                    headers=org["h"])
    assert r.status_code == 415 and code(r) == "unsupported_format"
    assert r.json()["detail"]["message"].startswith("This file format is not supported.")


def test_search_outage_returns_safe_503(client, org):
    ingested_doc(client, org, "Outage text.")

    def broken():
        raise ConnectionError("qdrant https://admin:pw@10.9.9.9 refused")

    with patch.object(rag_service, "get_index", broken):
        r = client.post("/knowledge/search", json={"query": "Outage text."}, headers=org["h"])
    assert r.status_code == 503 and code(r) == "search_unavailable"
    assert "10.9.9.9" not in r.text and "pw@" not in r.text


# ══════════════════════════════════════════════════════════════════════════════
# Retention and organization closure (§4, §11)
# ══════════════════════════════════════════════════════════════════════════════

def test_replaced_version_files_purged_after_30_days(client, org, session_factory):
    doc = ingested_doc(client, org, V1)
    v1 = doc["active_version_id"]
    replace(client, org, doc["id"], V2.encode())
    path = db_get(session_factory, KnowledgeDocumentVersionORM, v1).storage_path
    assert with_session(session_factory, lambda db: ks.purge_expired_version_files(db))["removed"] == 0
    db_update(session_factory, KnowledgeDocumentVersionORM, v1, retain_until=utc_now() - timedelta(minutes=1))
    assert with_session(session_factory, lambda db: ks.purge_expired_version_files(db))["removed"] == 1
    assert not Path(path).exists()
    meta = db_get(session_factory, KnowledgeDocumentVersionORM, v1)
    assert meta.version_number == 1 and meta.file_deleted_at and meta.checksum  # metadata kept


def _close(session_factory, org_id, days_ago):
    """Doc 20: closure is scheduled 30 days ahead (closing) and finalized after (closed)."""
    when = utc_now() - timedelta(days=days_ago)
    if days_ago >= 30:
        db_update(session_factory, OrganizationORM, org_id, status="closed", suspended_at=when,
                  closure_requested_at=when, closed_at=when + timedelta(days=30))
    else:
        db_update(session_factory, OrganizationORM, org_id, status="closing", suspended_at=when,
                  closure_requested_at=when, closure_scheduled_for=when + timedelta(days=30))


def test_closed_organization_knowledge_purged_after_30_days(client, org, other, session_factory, knowledge_index):
    a = ingested_doc(client, org, "Closed org document.")
    b = ingested_doc(client, other, "Recently closed org document.")
    _close(session_factory, org["organization_id"], 31)
    _close(session_factory, other["organization_id"], 10)
    res = with_session(session_factory, lambda db: ks.purge_closed_organizations(db))
    assert res["organizations"] == 1 and res["documents_deleted"] == 1
    assert db_get(session_factory, KnowledgeDocumentORM, a["id"]).status == "deleted"
    assert points(knowledge_index, document_id=a["id"]) == 0
    assert db_get(session_factory, KnowledgeDocumentORM, b["id"]).status == "ingested"   # inside recovery window
    assert points(knowledge_index, document_id=b["id"]) == 1
    actions = db_rows(session_factory, select(AuditLogORM.action).where(
        AuditLogORM.organization_id == org["organization_id"]))
    assert "knowledge.organization_purged" in actions
    # Running it again is safe and does nothing more.
    assert with_session(session_factory, lambda db: ks.purge_closed_organizations(db))["organizations"] == 0


def test_suspension_without_closure_request_keeps_knowledge(client, org, session_factory):
    a = ingested_doc(client, org, "Suspended but not closing.")
    db_update(session_factory, OrganizationORM, org["organization_id"], status="suspended",
              suspended_at=utc_now() - timedelta(days=90))
    with_session(session_factory, lambda db: ks.purge_closed_organizations(db))
    assert db_get(session_factory, KnowledgeDocumentORM, a["id"]).status == "ingested"


def test_maintenance_runs_every_step(client, org, session_factory):
    res = with_session(session_factory, lambda db: ks.run_maintenance(db))
    assert set(res) == {"stale_jobs", "cleanups", "stale_indexes", "version_files", "closed_organizations",
                        "stale_builds"}  # doc 21
    assert "error" not in res.values()


# ══════════════════════════════════════════════════════════════════════════════
# Legacy data (written before doc 13)
# ══════════════════════════════════════════════════════════════════════════════

def test_legacy_index_is_rebuilt_then_searchable_and_replaced_cleanly(client, org, session_factory, knowledge_index):
    """A migrated document: legacy chunk ids, vectors without index_id/version_id.

    Doc 21: a legacy build was embedded by another model, so it is excluded from search until
    ``queue_stale_rebuilds`` rebuilds it with the current embedding signature."""
    text = "Legacy document from before versions."
    doc = upload(client, org, text.encode())
    vid = doc["latest_version"]["id"]
    legacy = kp.legacy_index_id(vid)

    async def migrate_shape(db):
        d = await db.get(KnowledgeDocumentORM, doc["id"])
        v = await db.get(KnowledgeDocumentVersionORM, vid)
        v.status, v.indexed_job_id = "ingested", legacy
        d.status, d.active_version_id = "ingested", vid
        db.add(KnowledgeChunkORM(id=f"{doc['id']}-0", organization_id=org["organization_id"], document_id=doc["id"],
                                 version_id=vid, index_id=legacy, chunk_index="0", content=text, content_hash="h"))
        await db.commit()

    with_session(session_factory, migrate_shape)
    vec = knowledge_index.embeddings.embed_documents([text])[0]
    knowledge_index.client.upsert(knowledge_index.collection, points=[PointStruct(
        id=rag_service.point_id("legacy-0"), vector=vec,
        payload={"page_content": text, "metadata": {"chunk_id": f"{doc['id']}-0", "document_id": doc["id"],
                                                    "organization_id": org["organization_id"], "source": "old"}})])
    assert search(client, org, text) == []  # not comparable with current query vectors
    report = with_session(session_factory, lambda db: ks.stale_build_report(db, org["organization_id"]))
    assert report["totals"]["embedding_stale"] == 1
    res = with_session(session_factory, lambda db: ks.queue_stale_rebuilds(
        db, 20, org["organization_id"], run_inline=True))
    assert res["queued"] == 1
    [hit] = search(client, org, text)
    assert hit["version_id"] == vid and hit["chunk_id"].startswith(res["job_ids"][0])
    assert points(knowledge_index, document_id=doc["id"]) == 1  # the legacy vector was purged
    report = with_session(session_factory, lambda db: ks.stale_build_report(db, org["organization_id"]))
    assert report["totals"] == {"embedding_stale": 0, "chunking_stale": 0, "rebuilding": 0, "rebuild_failed": 0}
    assert replace(client, org, doc["id"], b"New text replacing the legacy one.").status_code == 202
    assert search(client, org, text) == []
    assert points(knowledge_index, document_id=doc["id"]) == 1  # only the new build's vector remains
