"""Knowledge document lifecycle (doc 13).

Documents, versions, ingestion jobs, atomic publication, deletion cleanup,
retention and maintenance. File contents, embeddings and Qdrant calls go
through ``rag_service``; files through ``storage_service``.

Invariants:
* at most one queued/processing job per version (partial unique index plus a
  document row lock), and a worker only runs a job it atomically claimed;
* a document is searchable only through ``active_version_id`` →
  ``indexed_job_id``; switching both happens in one transaction, so search
  never sees a half-built or stale index;
* failures store a safe error code and message; details go to server logs.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import delete, exists, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import knowledge_policy as kp
from app.core.config import settings
from app.core.knowledge_policy import IngestionCanceled, KnowledgeProcessingError
from app.models.base import utc_now
from app.models.knowledge import (
    KnowledgeChunkORM as Chunk,
    KnowledgeDocumentORM as Document,
    KnowledgeDocumentVersionORM as Version,
    KnowledgeIngestionJobORM as Job,
    KnowledgeSourceORM as Source,
)
from app.models.org import OrganizationORM
from app.ai_engine import vector_store
from app.services import notification_service, rag_service, storage_service
from app.services.audit_service import record_audit

logger = logging.getLogger(__name__)

DEFAULT_SOURCE_NAME = "Uploads"


class KnowledgeError(Exception):
    """A refused knowledge operation with a customer-safe code and message."""

    def __init__(self, code: str, message: str, status_code: int = 409, **extra):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.extra = extra


@dataclass
class JobOutcome:
    status: str                     # completed, failed, retrying, canceled, skipped, missing
    job_id: str | None = None
    error_code: str | None = None
    retry_in: int | None = None     # seconds, when the worker should retry


# ── Lookups ──────────────────────────────────────────────────────────────────

async def _fresh(db: AsyncSession, model, obj_id: str, *, lock: bool = False):
    q = select(model).where(model.id == obj_id).execution_options(populate_existing=True)
    if lock:
        q = q.with_for_update()
    return (await db.execute(q)).scalar_one_or_none()


async def lock_document(db: AsyncSession, document_id: str, organization_id: str) -> Document | None:
    """Row-lock one organization's document (serialises jobs, replace, delete)."""
    q = (
        select(Document)
        .where(Document.id == document_id, Document.organization_id == organization_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return (await db.execute(q)).scalar_one_or_none()


async def latest_version(db: AsyncSession, document_id: str) -> Version | None:
    q = select(Version).where(Version.document_id == document_id).order_by(Version.version_number.desc()).limit(1)
    return (await db.execute(q)).scalar_one_or_none()


async def latest_versions(db: AsyncSession, document_ids: list[str]) -> dict[str, Version]:
    if not document_ids:
        return {}
    rows = (
        await db.execute(
            select(Version).where(Version.document_id.in_(document_ids)).order_by(Version.version_number)
        )
    ).scalars().all()
    return {v.document_id: v for v in rows}  # ascending, so the last one wins


async def active_job(db: AsyncSession, document_id: str) -> Job | None:
    q = (
        select(Job)
        .where(Job.document_id == document_id, Job.status.in_(kp.JOB_ACTIVE))
        .order_by(Job.created_at.desc())
        .limit(1)
        .execution_options(populate_existing=True)
    )
    return (await db.execute(q)).scalar_one_or_none()


async def latest_job(db: AsyncSession, document_id: str) -> Job | None:
    q = select(Job).where(Job.document_id == document_id).order_by(Job.created_at.desc()).limit(1)
    return (await db.execute(q)).scalar_one_or_none()


def sync_document_status(doc: Document, latest: Version | None) -> None:
    """Derive the document status (doc 13 §2.3)."""
    if doc.status in kp.DOC_GONE:
        return
    if doc.active_version_id:
        doc.status, doc.error_code, doc.error_message = kp.DOC_INGESTED, None, None
        return
    status = {
        kp.VER_PROCESSING: kp.DOC_PROCESSING,
        kp.VER_INGESTED: kp.DOC_INGESTED,
        kp.VER_EMPTY_CONTENT: kp.DOC_EMPTY_CONTENT,
        kp.VER_FAILED: kp.DOC_FAILED,
    }.get(latest.status if latest else None, kp.DOC_PENDING)
    doc.status = status
    if status in (kp.DOC_FAILED, kp.DOC_EMPTY_CONTENT) and latest is not None:
        doc.error_code, doc.error_message = latest.error_code, latest.error_message
    else:
        doc.error_code, doc.error_message = None, None


# ── Sources ──────────────────────────────────────────────────────────────────

async def get_or_create_default_source(db: AsyncSession, organization_id: str) -> Source:
    src = (
        await db.execute(
            select(Source).where(
                Source.organization_id == organization_id,
                Source.name == DEFAULT_SOURCE_NAME,
                Source.status != kp.SOURCE_DELETED,
            ).limit(1)
        )
    ).scalar_one_or_none()
    if src:
        return src
    src = Source(organization_id=organization_id, name=DEFAULT_SOURCE_NAME, source_type=kp.SOURCE_FILE_UPLOAD)
    db.add(src)
    await db.flush()
    return src


async def get_live_source(db: AsyncSession, source_id: str, organization_id: str) -> Source | None:
    return (
        await db.execute(
            select(Source).where(
                Source.id == source_id,
                Source.organization_id == organization_id,
                Source.status != kp.SOURCE_DELETED,
            )
        )
    ).scalar_one_or_none()


# ── Upload and replacement ───────────────────────────────────────────────────

def checksum_of(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


async def find_duplicate(
    db: AsyncSession, organization_id: str, environment: str, checksum: str, exclude_document_id: str | None = None,
) -> str | None:
    """Same content already present in this organization and environment.

    Checks live documents and versions still being processed. Never looks
    at other organizations, so it cannot reveal their content.
    """
    q = select(Document.id).where(
        Document.organization_id == organization_id,
        Document.environment == environment,
        Document.checksum == checksum,
        Document.status.not_in(kp.DOC_GONE),
    )
    if exclude_document_id:
        q = q.where(Document.id != exclude_document_id)
    hit = (await db.execute(q.limit(1))).scalar_one_or_none()
    if hit:
        return hit
    q2 = (
        select(Version.document_id)
        .join(Document, Document.id == Version.document_id)
        .where(
            Version.organization_id == organization_id,
            Document.environment == environment,
            Version.checksum == checksum,
            Version.status.in_((kp.VER_PENDING, kp.VER_PROCESSING)),
            Document.status.not_in(kp.DOC_GONE),
        )
    )
    if exclude_document_id:
        q2 = q2.where(Version.document_id != exclude_document_id)
    return (await db.execute(q2.limit(1))).scalar_one_or_none()


def _duplicate_error(existing_document_id: str) -> KnowledgeError:
    return KnowledgeError(
        "duplicate_document", kp.error_message("duplicate_document"), 409,
        existing_document_id=existing_document_id,
    )


def _store_file(organization_id: str, doc: Document, version: Version, ext: str, content: bytes) -> None:
    provider, key, path = storage_service.save_document_bytes(
        organization_id, doc.id, ext, content, version_id=version.id
    )
    version.storage_provider, version.storage_key, version.storage_path = provider, key, path


def _mirror_version(doc: Document, version: Version) -> None:
    """Document file fields follow its active (or newest unpublished) version."""
    doc.content_type = version.content_type
    doc.storage_provider = version.storage_provider
    doc.storage_key = version.storage_key
    doc.storage_path = version.storage_path
    doc.file_size_bytes = version.file_size_bytes
    doc.checksum = version.checksum


async def create_document(
    db: AsyncSession,
    *,
    organization_id: str,
    environment: str,
    source_id: str,
    filename: str | None,
    content_type: str | None,
    content: bytes,
    ext: str,
    actor_user_id: str | None,
) -> tuple[Document, Version]:
    """New document with version 1 (status ``pending``). Caller commits.

    The stored file is written before the commit; callers remove it if the
    commit fails (``discard_version_file``).
    """
    checksum = checksum_of(content)
    dup = await find_duplicate(db, organization_id, environment, checksum)
    if dup:
        raise _duplicate_error(dup)
    doc = Document(
        organization_id=organization_id,
        source_id=source_id,
        title=filename or "Untitled",
        content_type=content_type or "text/plain",
        file_size_bytes=len(content),
        checksum=checksum,
        status=kp.DOC_PENDING,
        environment=environment,
    )
    db.add(doc)
    await db.flush()
    version = Version(
        organization_id=organization_id,
        document_id=doc.id,
        version_number=1,
        status=kp.VER_PENDING,
        original_filename=filename,
        content_type=content_type or "text/plain",
        file_size_bytes=len(content),
        checksum=checksum,
        created_by_user_id=actor_user_id,
    )
    db.add(version)
    await db.flush()
    _store_file(organization_id, doc, version, ext, content)
    _mirror_version(doc, version)
    return doc, version


async def create_replacement_version(
    db: AsyncSession,
    *,
    doc: Document,
    filename: str | None,
    content_type: str | None,
    content: bytes,
    ext: str,
    actor_user_id: str | None,
) -> Version:
    """Add version N+1 to a locked document. The active version stays searchable."""
    if doc.status in kp.DOC_GONE:
        raise KnowledgeError("document_deleting", "This document is being deleted.", 409)
    if await active_job(db, doc.id):
        raise KnowledgeError(
            "processing_in_progress",
            "This document is already being processed. Cancel it or wait for it to finish.",
            409,
        )
    checksum = checksum_of(content)
    active = await db.get(Version, doc.active_version_id) if doc.active_version_id else None
    if active is not None and active.checksum == checksum:
        raise KnowledgeError(
            "identical_content",
            "This file is identical to the current version. Use re-index to rebuild its search index.",
            409,
        )
    dup = await find_duplicate(db, doc.organization_id, doc.environment, checksum, exclude_document_id=doc.id)
    if dup:
        raise _duplicate_error(dup)

    now = utc_now()
    latest = await latest_version(db, doc.id)
    if latest is not None and latest.id != doc.active_version_id and latest.status not in (
        kp.VER_SUPERSEDED, kp.VER_DELETED,
    ):
        # An unpublished attempt (pending, failed, empty, canceled) is replaced;
        # its file follows the normal 30-day retention.
        latest.status = kp.VER_SUPERSEDED
        latest.superseded_at = now
        latest.retain_until = now + timedelta(days=kp.VERSION_RETENTION_DAYS)

    version = Version(
        organization_id=doc.organization_id,
        document_id=doc.id,
        version_number=(latest.version_number if latest else 0) + 1,
        status=kp.VER_PENDING,
        original_filename=filename,
        content_type=content_type or "text/plain",
        file_size_bytes=len(content),
        checksum=checksum,
        created_by_user_id=actor_user_id,
    )
    db.add(version)
    await db.flush()
    _store_file(doc.organization_id, doc, version, ext, content)
    if not doc.active_version_id:
        _mirror_version(doc, version)
    sync_document_status(doc, version)
    return version


def discard_version_file(version: Version | None) -> None:
    if version is not None:
        storage_service.delete_document_object(version.storage_provider, version.storage_key, version.storage_path)


# ── Jobs: create, dispatch, cancel, retry ────────────────────────────────────

async def start_job(
    db: AsyncSession, *, doc: Document, version: Version, kind: str, actor_user_id: str | None = None,
) -> tuple[Job, bool]:
    """Queue a job for a version, or return the document's active job.

    Caller holds the document lock and commits. The partial unique index
    ``ux_knowledge_ingestion_jobs_active_version`` backs this check.
    """
    existing = await active_job(db, doc.id)
    if existing:
        return existing, False
    job = Job(
        organization_id=doc.organization_id,
        document_id=doc.id,
        version_id=version.id,
        kind=kind,
        status=kp.JOB_QUEUED,
        requested_by_user_id=actor_user_id,
    )
    db.add(job)
    if kind == kp.JOB_KIND_INGEST:
        version.status = kp.VER_PROCESSING
        version.error_code = version.error_message = None
        sync_document_status(doc, version if not doc.active_version_id else None)
    await db.flush()
    return job, True


def dispatch(job_id: str, countdown: int | None = None) -> bool:
    """Send a job to the Celery worker. False when no broker is configured or reachable."""
    if not settings.REDIS_URL:
        return False
    try:
        from app.background.tasks import process_document_ingestion_task

        if countdown:
            process_document_ingestion_task.apply_async((job_id,), countdown=countdown)
        else:
            process_document_ingestion_task.delay(job_id)
        return True
    except Exception:
        logger.exception("knowledge.job.dispatch_failed", extra={"job_id": job_id})
        return False


async def request_ingest(
    db: AsyncSession, *, doc: Document, force: bool = False, actor_user_id: str | None = None,
) -> tuple[Job | None, bool]:
    """``POST /ingest``: process the newest version, or re-index with ``force``.

    Returns (job, created). (None, False) means already ingested, nothing to do.
    """
    _ensure_not_deleting(doc)
    existing = await active_job(db, doc.id)
    if existing:
        return existing, False
    latest = await latest_version(db, doc.id)
    if latest is None:
        raise KnowledgeError("no_version", "This document has no file to process.", 409)
    if doc.active_version_id:
        if latest.id != doc.active_version_id and latest.status == kp.VER_PENDING:
            return await start_job(db, doc=doc, version=latest, kind=kp.JOB_KIND_INGEST, actor_user_id=actor_user_id)
        if force:
            active = await db.get(Version, doc.active_version_id)
            return await start_job(db, doc=doc, version=active, kind=kp.JOB_KIND_REINDEX, actor_user_id=actor_user_id)
        return None, False
    if latest.status in (kp.VER_FAILED, kp.VER_EMPTY_CONTENT) and not kp.is_retryable(latest.error_code):
        raise _not_retryable(latest.error_code)
    return await start_job(db, doc=doc, version=latest, kind=kp.JOB_KIND_INGEST, actor_user_id=actor_user_id)


async def request_reindex(db: AsyncSession, *, doc: Document, actor_user_id: str | None = None) -> tuple[Job, bool]:
    """Rebuild the active version's index; the current index stays live until the new one is ready."""
    _ensure_not_deleting(doc)
    existing = await active_job(db, doc.id)
    if existing:
        return existing, False
    if not doc.active_version_id:
        raise KnowledgeError("not_ingested", "Only ingested documents can be re-indexed.", 409)
    active = await db.get(Version, doc.active_version_id)
    return await start_job(db, doc=doc, version=active, kind=kp.JOB_KIND_REINDEX, actor_user_id=actor_user_id)


async def request_retry(db: AsyncSession, *, doc: Document, actor_user_id: str | None = None) -> tuple[Job, bool]:
    """Retry the most recent failed or canceled job (same version, same kind)."""
    _ensure_not_deleting(doc)
    existing = await active_job(db, doc.id)
    if existing:
        return existing, False
    last = await latest_job(db, doc.id)
    if last is None or last.status not in (kp.JOB_FAILED, kp.JOB_CANCELED):
        raise KnowledgeError("nothing_to_retry", "There is no failed processing to retry.", 409)
    version = await db.get(Version, last.version_id)
    if last.kind == kp.JOB_KIND_REINDEX:
        if doc.active_version_id != version.id:
            raise KnowledgeError("nothing_to_retry", "There is no failed processing to retry.", 409)
        return await start_job(db, doc=doc, version=version, kind=kp.JOB_KIND_REINDEX, actor_user_id=actor_user_id)
    if version.status not in (kp.VER_FAILED, kp.VER_EMPTY_CONTENT, kp.VER_CANCELED, kp.VER_PENDING):
        raise KnowledgeError("nothing_to_retry", "There is no failed processing to retry.", 409)
    code = version.error_code or last.error_code
    if not kp.is_retryable(code):
        raise _not_retryable(code)
    return await start_job(db, doc=doc, version=version, kind=kp.JOB_KIND_INGEST, actor_user_id=actor_user_id)


def _not_retryable(code: str | None) -> KnowledgeError:
    return KnowledgeError(
        "not_retryable", f"{kp.error_message(code or 'unexpected_error')} Upload a new version instead.", 409,
    )


def _ensure_not_deleting(doc: Document) -> None:
    if doc.status in kp.DOC_GONE:
        raise KnowledgeError("document_deleting", "This document is being deleted.", 409)


async def cancel_job(db: AsyncSession, *, doc: Document, job_id: str) -> Job:
    """Cancel one job of a locked document. Idempotent; caller commits.

    Queued jobs are canceled at once (a worker can no longer claim them).
    Processing jobs get ``cancel_requested_at``; the worker checks it before
    embedding and again before publishing, and never publishes afterwards.
    """
    job = (
        await db.execute(
            select(Job).where(
                Job.id == job_id, Job.document_id == doc.id, Job.organization_id == doc.organization_id,
            ).execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if job is None:
        raise KnowledgeError("not_found", "Ingestion job not found.", 404)
    if job.status == kp.JOB_CANCELED:
        return job
    if job.status in (kp.JOB_COMPLETED, kp.JOB_FAILED):
        raise KnowledgeError("job_not_cancelable", "This job has already finished.", 409)
    await _cancel_jobs(db, [job])
    return await _fresh(db, Job, job_id)


async def _cancel_jobs(db: AsyncSession, jobs: list[Job], code: str = "canceled") -> None:
    now = utc_now()
    for job in jobs:
        res = await db.execute(
            update(Job)
            .where(Job.id == job.id, Job.status == kp.JOB_QUEUED)
            .values(status=kp.JOB_CANCELED, cancel_requested_at=now, completed_at=now,
                    error_code=code, error=kp.error_message(code), updated_at=now)
            .execution_options(synchronize_session=False)
        )
        if res.rowcount == 1:
            await _settle_version_after_stop(db, job.id, kp.VER_CANCELED, None)
        else:
            await db.execute(
                update(Job)
                .where(Job.id == job.id, Job.status == kp.JOB_PROCESSING, Job.cancel_requested_at.is_(None))
                .values(cancel_requested_at=now, updated_at=now)
                .execution_options(synchronize_session=False)
            )


async def _settle_version_after_stop(db: AsyncSession, job_id: str, version_status: str, code: str | None) -> None:
    job = await _fresh(db, Job, job_id)
    if job is None or job.kind != kp.JOB_KIND_INGEST:
        return
    version = await _fresh(db, Version, job.version_id)
    doc = await _fresh(db, Document, job.document_id)
    if version is not None and version.status in (kp.VER_PENDING, kp.VER_PROCESSING):
        version.status = version_status
        version.error_code = code
        version.error_message = kp.error_message(code) if code else None
    if doc is not None:
        sync_document_status(doc, await latest_version(db, doc.id))


# ── Running a job (worker or inline) ─────────────────────────────────────────

async def run_ingestion_job(db: AsyncSession, job_id: str, *, allow_auto_retry: bool = True) -> JobOutcome:
    """Run one job end to end. Commits as it goes. Never raises for job failures.

    ``allow_auto_retry`` is True in the Celery worker (which can wait); inline
    runs mark transient failures as failed and the user retries.
    """
    now = utc_now()
    claimed = await db.execute(
        update(Job)
        .where(Job.id == job_id, Job.status == kp.JOB_QUEUED)
        .values(status=kp.JOB_PROCESSING, started_at=now, completed_at=None, next_retry_at=None,
                attempts=Job.attempts + 1, updated_at=now)
        .execution_options(synchronize_session=False)
    )
    await db.commit()
    if claimed.rowcount != 1:
        # Canceled, already running, finished, or a duplicate delivery.
        exists_ = await db.get(Job, job_id)
        return JobOutcome("skipped" if exists_ else "missing", job_id)

    try:
        return await asyncio.wait_for(
            _run_claimed(db, job_id, allow_auto_retry), timeout=kp.PROCESSING_TIMEOUT_SECONDS,
        )
    except asyncio.TimeoutError:
        logger.error("knowledge.job.timeout", extra={"job_id": job_id})
        return await _fail(db, job_id, "processing_timeout", allow_auto_retry)


async def _run_claimed(db: AsyncSession, job_id: str, allow_auto_retry: bool) -> JobOutcome:
    job = await _fresh(db, Job, job_id)
    version = await _fresh(db, Version, job.version_id)
    doc = await _fresh(db, Document, job.document_id)
    org = await db.get(OrganizationORM, job.organization_id)
    if (
        version is None or doc is None or org is None
        or version.document_id != doc.id
        or doc.organization_id != job.organization_id
        or version.organization_id != job.organization_id
    ):
        logger.error("knowledge.job.inconsistent", extra={"job_id": job_id})
        return await _fail(db, job_id, "unexpected_error", False)
    if doc.status in kp.DOC_GONE or job.cancel_requested_at:
        return await _finish_canceled(db, job_id)
    if org.status != "active":
        return await _fail(db, job_id, "organization_inactive", False)
    if job.kind == kp.JOB_KIND_REINDEX and doc.active_version_id != version.id:
        return await _finish_canceled(db, job_id)

    source = await db.get(Source, doc.source_id) if doc.source_id else None
    source_name = source.name if source else ""
    try:
        # Doc 21: the build records how its vectors and chunks are made (stale detection, stage 8).
        cfg = kp.current_chunking_config()
        descriptor = vector_store.embedding_descriptor()
        signature = vector_store.embedding_signature(descriptor)
        job.embedding_signature, job.embedding_config = signature, descriptor
        job.chunking_signature, job.chunking_config = cfg.signature, cfg.as_dict()
        await db.commit()

        segments = await asyncio.to_thread(rag_service.extract_segments, version.storage_path, version.content_type)
        canonical_sha, drafts = rag_service.build_chunks(segments, cfg)
        if not drafts:
            raise KnowledgeProcessingError("empty_content")
        await _check_cancel(db, job_id)

        chunks = [
            (
                f"{job_id}-{d.index}",
                d.text,
                {
                    "chunk_id": f"{job_id}-{d.index}",
                    "document_id": doc.id,
                    "version_id": version.id,
                    "index_id": job_id,
                    "organization_id": doc.organization_id,
                    "environment": doc.environment,
                    "source": source_name or doc.title,
                    "source_id": doc.source_id,
                    "title": doc.title,
                    "chunk_index": d.index,
                    "char_start": d.char_start,
                    "char_end": d.char_end,
                    "page_start": d.page_start,
                    "page_end": d.page_end,
                    "content_hash": d.content_hash,
                    "token_estimate": d.token_estimate,
                    "embedding_signature": signature,
                    "chunking_signature": cfg.signature,
                },
            )
            for d in drafts
        ]

        # Retry safety: remove anything an earlier attempt of this build left behind, in every
        # collection, before writing (even if that attempt's own purge failed).
        try:
            await asyncio.to_thread(
                rag_service.delete_vectors, doc.organization_id, document_id=doc.id, index_id=job_id,
            )
        except Exception:
            logger.exception("knowledge.index.pre_purge_failed", extra={"job_id": job_id})
            raise KnowledgeProcessingError("indexing_unavailable") from None

        # Embed and upsert batch by batch (bounded memory). The build is not searchable until
        # _publish, so partially written batches are never visible.
        batch_size = int(settings.EMBEDDING_BATCH_SIZE)
        for start in range(0, len(chunks), batch_size):
            batch = chunks[start:start + batch_size]
            vectors = await asyncio.to_thread(rag_service.embed_documents, [text for _, text, _ in batch])
            await asyncio.to_thread(rag_service.upsert_points, batch, vectors)
            await _check_cancel(db, job_id)

        # Never publish a partial build.
        try:
            stored = await asyncio.to_thread(rag_service.count_build, doc.organization_id, doc.id, job_id)
        except Exception:
            logger.exception("knowledge.index.count_failed", extra={"job_id": job_id})
            raise KnowledgeProcessingError("indexing_unavailable") from None
        if stored != len(chunks):
            logger.error("knowledge.index.count_mismatch",
                         extra={"job_id": job_id, "expected": len(chunks), "stored": stored})
            raise KnowledgeProcessingError("indexing_unavailable")
        return await _publish(db, job_id, chunks, canonical_sha=canonical_sha)
    except IngestionCanceled:
        return await _finish_canceled(db, job_id)
    except KnowledgeProcessingError as exc:
        logger.warning("knowledge.job.failed", extra={"job_id": job_id, "error_code": exc.code,
                                                       "error_class": exc.error_class})
        return await _fail(db, job_id, exc.code, allow_auto_retry, error_class=exc.error_class)
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.exception("knowledge.job.unexpected_error", extra={"job_id": job_id})
        return await _fail(db, job_id, "unexpected_error", allow_auto_retry)


_CHUNK_META_FIELDS = ("char_start", "char_end", "page_start", "page_end", "token_estimate",
                      "embedding_signature", "chunking_signature")


async def _check_cancel(db: AsyncSession, job_id: str) -> None:
    row = (
        await db.execute(
            select(Job.status, Job.cancel_requested_at, Document.status)
            .join(Document, Document.id == Job.document_id)
            .where(Job.id == job_id)
        )
    ).first()
    await db.commit()  # end the read so the next check sees new commits
    if row is None or row[0] != kp.JOB_PROCESSING or row[1] is not None or row[2] in kp.DOC_GONE:
        raise IngestionCanceled()


async def _publish(
    db: AsyncSession, job_id: str, chunks: list[tuple[str, str, dict]], *, canonical_sha: str | None = None,
) -> JobOutcome:
    """Atomically make this build the searchable index (one transaction)."""
    job = await _fresh(db, Job, job_id)
    doc = await _fresh(db, Document, job.document_id, lock=True)
    job = await _fresh(db, Job, job_id, lock=True)
    if job.status != kp.JOB_PROCESSING or job.cancel_requested_at or doc.status in kp.DOC_GONE:
        raise IngestionCanceled()
    version = await _fresh(db, Version, job.version_id)
    now = utc_now()
    stale: list[tuple[str, str]] = []  # (document_id, index_id)

    if job.kind == kp.JOB_KIND_INGEST:
        dup = await find_duplicate(db, doc.organization_id, doc.environment, version.checksum or "",
                                   exclude_document_id=doc.id) if version.checksum else None
        if dup:
            raise KnowledgeProcessingError("duplicate_document")
        previous_id = doc.active_version_id
        if previous_id and previous_id != version.id:
            previous = await _fresh(db, Version, previous_id)
            previous.status = kp.VER_SUPERSEDED
            previous.superseded_at = now
            previous.retain_until = now + timedelta(days=kp.VERSION_RETENTION_DAYS)
            if previous.indexed_job_id:
                stale.append((doc.id, previous.indexed_job_id))
        version.status = kp.VER_INGESTED
        version.published_at = now
        version.error_code = version.error_message = None
        doc.active_version_id = version.id
        _mirror_version(doc, version)
    elif doc.active_version_id != version.id:
        raise IngestionCanceled()  # the version was replaced while re-indexing

    if version.indexed_job_id and version.indexed_job_id != job.id:
        stale.append((doc.id, version.indexed_job_id))
    version.indexed_job_id = job.id
    version.chunk_count = len(chunks)
    for chunk_id, text, meta in chunks:
        db.add(Chunk(
            id=chunk_id,
            organization_id=doc.organization_id,
            document_id=doc.id,
            version_id=version.id,
            index_id=job.id,
            chunk_index=str(meta["chunk_index"]),
            content=text,
            content_hash=meta.get("content_hash") or rag_service._content_hash(text),
            # Doc 21, D10: kept as a string for compatibility; the same approximation as
            # ``token_estimate`` (not a tokenizer count).
            token_count=str(meta.get("token_estimate", kp.token_estimate(text))),
            embedding_id=rag_service.point_id(chunk_id),
            metadata_json={
                "source": meta["source"], "title": meta["title"], "version_id": version.id,
                **{k: meta.get(k) for k in _CHUNK_META_FIELDS},
            },
            created_at=now.isoformat(),
        ))
    doc.status, doc.error_code, doc.error_message = kp.DOC_INGESTED, None, None
    job.status = kp.JOB_COMPLETED
    job.completed_at = now
    job.chunks_created = len(chunks)
    job.error_code = job.error = None
    job.metadata_json = {"chunks": len(chunks), "version_number": version.version_number,
                         "canonical_text_sha256": canonical_sha}
    if job.kind != kp.JOB_KIND_REINDEX:                       # a rebuild changes nothing for people
        notification_service.add(
            db, doc.organization_id, "kb_document_ready", f"Document ready: {doc.title}",
            f"The AI can now answer from it ({len(chunks)} passages).", link="/knowledge-base")
    await db.commit()

    for document_id, index_id in stale:
        await purge_index_quietly(db, doc.organization_id, document_id, index_id)
    return JobOutcome(kp.JOB_COMPLETED, job_id)


async def _fail(
    db: AsyncSession, job_id: str, code: str, allow_auto_retry: bool, *, error_class: str | None = None,
) -> JobOutcome:
    await db.rollback()
    job = await _fresh(db, Job, job_id)
    if job is None:
        return JobOutcome("missing", job_id)
    # Nothing from this attempt may stay behind (it was never searchable).
    await purge_index_quietly(db, job.organization_id, job.document_id, job.id)
    job = await _fresh(db, Job, job_id)
    # Loaded after the purge: a failed purge rolls the session back, which expires objects
    # loaded before it (reading them then fails with MissingGreenlet). Found by doc 21.
    doc = await _fresh(db, Document, job.document_id)
    if error_class:
        # Operators see why (e.g. rate_limited); customers only ever see the safe message.
        job.metadata_json = {**(job.metadata_json or {}), "last_error_class": error_class}
    now = utc_now()
    message = kp.error_message(code)
    if (
        allow_auto_retry and kp.is_transient(code) and job.auto_retries < kp.MAX_AUTO_RETRIES
        and not job.cancel_requested_at and doc is not None and doc.status not in kp.DOC_GONE
    ):
        job.auto_retries += 1
        delay = kp.retry_delay_seconds(job.auto_retries)
        job.status = kp.JOB_QUEUED
        job.next_retry_at = now + timedelta(seconds=delay)
        job.error_code, job.error = code, message
        job.index_purged_at = None
        await db.commit()
        return JobOutcome("retrying", job_id, code, retry_in=delay)

    job.status = kp.JOB_FAILED
    job.completed_at = now
    job.error_code, job.error = code, message
    version_status = kp.VER_EMPTY_CONTENT if code == "empty_content" else kp.VER_FAILED
    await _settle_version_after_stop(db, job_id, version_status, code)
    if doc is not None and doc.status not in kp.DOC_GONE:
        notification_service.add(
            db, job.organization_id, "kb_document_failed", f"Document failed: {doc.title}",
            f"{message} Retry it on the Knowledge page.", link="/knowledge-base")
    await db.commit()
    if doc is not None and doc.status == kp.DOC_DELETING:
        await cleanup_document(db, doc.id)
    return JobOutcome(kp.JOB_FAILED, job_id, code)


async def _finish_canceled(db: AsyncSession, job_id: str) -> JobOutcome:
    await db.rollback()
    job = await _fresh(db, Job, job_id)
    if job is None:
        return JobOutcome("missing", job_id)
    await purge_index_quietly(db, job.organization_id, job.document_id, job.id)
    job = await _fresh(db, Job, job_id)
    now = utc_now()
    job.status = kp.JOB_CANCELED
    job.completed_at = now
    job.cancel_requested_at = job.cancel_requested_at or now
    job.error_code, job.error = "canceled", kp.error_message("canceled")
    await _settle_version_after_stop(db, job_id, kp.VER_CANCELED, None)
    await db.commit()
    doc = await _fresh(db, Document, job.document_id)
    if doc is not None and doc.status == kp.DOC_DELETING:
        await cleanup_document(db, doc.id)
    return JobOutcome(kp.JOB_CANCELED, job_id, "canceled")


# ── Index cleanup ────────────────────────────────────────────────────────────

async def purge_index(db: AsyncSession, organization_id: str, document_id: str, index_id: str) -> None:
    """Remove one index build's vectors and chunk rows. Strict, idempotent; commits."""
    await asyncio.to_thread(
        rag_service.delete_vectors, organization_id, document_id=document_id, index_id=index_id,
    )
    now = utc_now()
    await db.execute(
        delete(Chunk).where(
            Chunk.organization_id == organization_id, Chunk.document_id == document_id, Chunk.index_id == index_id,
        )
    )
    await db.execute(
        update(Job).where(Job.id == index_id).values(index_purged_at=now).execution_options(synchronize_session=False)
    )
    # A superseded version no longer points at a removed build.
    await db.execute(
        update(Version)
        .where(Version.document_id == document_id, Version.indexed_job_id == index_id,
               Version.status != kp.VER_INGESTED)
        .values(indexed_job_id=None)
        .execution_options(synchronize_session=False)
    )
    await db.commit()


async def purge_index_quietly(db: AsyncSession, organization_id: str, document_id: str, index_id: str) -> bool:
    """Purge, logging failures; the maintenance task retries (the build is not searchable)."""
    try:
        await purge_index(db, organization_id, document_id, index_id)
        return True
    except Exception:
        await db.rollback()
        logger.exception("knowledge.index.purge_failed", extra={"document_id": document_id, "index_id": index_id})
        return False


# ── Deletion ─────────────────────────────────────────────────────────────────

async def request_deletion(db: AsyncSession, *, doc: Document, actor_user_id: str | None, reason: str | None = None) -> None:
    """Mark a locked document ``deleting`` and stop its jobs. Caller commits.

    From this commit on the document is excluded from search (search only
    uses documents with status ``ingested``).
    """
    if doc.status == kp.DOC_DELETED:
        return
    if doc.status != kp.DOC_DELETING:
        now = utc_now()
        doc.status = kp.DOC_DELETING
        doc.deletion_requested_at = now
        doc.next_cleanup_at = now
        doc.checksum = None  # the same file may be uploaded again
        record_audit(
            db, organization_id=doc.organization_id, actor_user_id=actor_user_id,
            action="knowledge.document_deletion_requested", resource_type="knowledge_document",
            resource_id=doc.id, metadata={"title": doc.title, "environment": doc.environment, "reason": reason},
        )
    jobs = (
        await db.execute(select(Job).where(Job.document_id == doc.id, Job.status.in_(kp.JOB_ACTIVE)))
    ).scalars().all()
    await _cancel_jobs(db, list(jobs))


async def cleanup_document(db: AsyncSession, document_id: str) -> str:
    """Remove a ``deleting`` document's vectors, files and chunks; then mark it ``deleted``.

    Idempotent and safe to run repeatedly. On failure the document stays
    ``deleting`` (never searchable), the failure is recorded and a retry is
    scheduled. Returns the resulting status.
    """
    doc = await _fresh(db, Document, document_id, lock=True)
    if doc is None:
        return "missing"
    if doc.status != kp.DOC_DELETING:
        await db.commit()
        return doc.status
    now = utc_now()
    org_id = doc.organization_id

    running = (
        await db.execute(select(func.count()).select_from(Job).where(
            Job.document_id == doc.id, Job.status == kp.JOB_PROCESSING))
    ).scalar_one()
    if running:
        # The worker sees the deletion, cancels itself and calls us again.
        doc.cleanup_error_code = "waiting_for_ingestion"
        doc.next_cleanup_at = now + timedelta(seconds=kp.CLEANUP_BACKOFF_SECONDS)
        await db.commit()
        return kp.DOC_DELETING
    queued = (await db.execute(select(Job).where(Job.document_id == doc.id, Job.status == kp.JOB_QUEUED))).scalars().all()
    await _cancel_jobs(db, list(queued))

    try:
        await asyncio.to_thread(rag_service.delete_vectors, org_id, document_id=doc.id)
    except Exception:
        logger.exception("knowledge.cleanup.index_failed", extra={"document_id": doc.id})
        return await _cleanup_failed(db, doc, "index_cleanup_failed")

    versions = (await db.execute(select(Version).where(Version.document_id == doc.id))).scalars().all()
    try:
        for v in versions:
            if v.storage_path or v.storage_key:
                storage_service.delete_document_object_strict(v.storage_provider, v.storage_key, v.storage_path)
        if doc.storage_path or doc.storage_key:
            storage_service.delete_document_object_strict(doc.storage_provider, doc.storage_key, doc.storage_path)
    except OSError:
        logger.exception("knowledge.cleanup.storage_failed", extra={"document_id": doc.id})
        return await _cleanup_failed(db, doc, "storage_cleanup_failed")

    await db.execute(delete(Chunk).where(Chunk.document_id == doc.id, Chunk.organization_id == org_id))
    await db.execute(delete(Job).where(Job.document_id == doc.id, Job.organization_id == org_id))
    for v in versions:
        v.status = kp.VER_DELETED
        v.storage_path = v.storage_key = v.checksum = None
        v.indexed_job_id = None
        v.error_code = v.error_message = None
        v.file_deleted_at = v.file_deleted_at or now
    doc.active_version_id = None
    doc.status = kp.DOC_DELETED
    doc.deleted_at = now
    doc.storage_path = doc.storage_key = doc.checksum = None
    doc.error_code = doc.error_message = None
    doc.cleanup_error_code = None
    doc.next_cleanup_at = None
    record_audit(
        db, organization_id=org_id, actor_user_id=None, action="knowledge.document_deleted",
        resource_type="knowledge_document", resource_id=doc.id,
        metadata={"title": doc.title, "environment": doc.environment, "versions": len(versions)},
    )
    await db.commit()
    return kp.DOC_DELETED


async def _cleanup_failed(db: AsyncSession, doc: Document, code: str) -> str:
    doc.cleanup_attempts = (doc.cleanup_attempts or 0) + 1
    doc.cleanup_error_code = code
    delay = kp.cleanup_delay_seconds(doc.cleanup_attempts)
    doc.next_cleanup_at = utc_now() + timedelta(seconds=delay)
    doc_id = doc.id
    await db.commit()
    schedule_cleanup(doc_id, delay)
    return kp.DOC_DELETING


def schedule_cleanup(document_id: str, countdown: int) -> bool:
    if not settings.REDIS_URL:
        return False  # the next DELETE or the maintenance task retries
    try:
        from app.background.tasks import cleanup_knowledge_document_task

        cleanup_knowledge_document_task.apply_async((document_id,), countdown=countdown)
        return True
    except Exception:
        logger.exception("knowledge.cleanup.schedule_failed", extra={"document_id": document_id})
        return False


async def delete_document(db: AsyncSession, *, doc: Document, actor_user_id: str | None) -> str:
    """Full deletion workflow for a locked document. Returns the final status."""
    await request_deletion(db, doc=doc, actor_user_id=actor_user_id)
    doc_id = doc.id
    await db.commit()
    return await cleanup_document(db, doc_id)


async def delete_source(db: AsyncSession, *, source: Source, actor_user_id: str | None) -> bool:
    """Soft-delete a source and delete its documents. True when every document is gone."""
    source.status = kp.SOURCE_DELETED
    record_audit(
        db, organization_id=source.organization_id, actor_user_id=actor_user_id,
        action="knowledge.source_deleted", resource_type="knowledge_source", resource_id=source.id,
        metadata={"name": source.name},
    )
    await db.commit()
    doc_ids = (
        await db.execute(select(Document.id).where(
            Document.source_id == source.id, Document.organization_id == source.organization_id,
            Document.status != kp.DOC_DELETED))
    ).scalars().all()
    done = True
    for doc_id in doc_ids:
        doc = await lock_document(db, doc_id, source.organization_id)
        if doc is None:
            continue
        if await delete_document(db, doc=doc, actor_user_id=actor_user_id) != kp.DOC_DELETED:
            done = False
    return done


# ── Organization suspension and closure ──────────────────────────────────────

async def cancel_organization_jobs(db: AsyncSession, organization_id: str) -> int:
    """Stop an organization's queued and running jobs (suspension). Caller commits."""
    jobs = (
        await db.execute(select(Job).where(Job.organization_id == organization_id, Job.status.in_(kp.JOB_ACTIVE)))
    ).scalars().all()
    await _cancel_jobs(db, list(jobs), code="organization_inactive")
    return len(jobs)


def _closure_cutoff(now: datetime) -> datetime:
    return now - timedelta(days=kp.CLOSURE_RETENTION_DAYS)


async def closed_organization_ids(db: AsyncSession, now: datetime | None = None,
                                  organization_ids: list[str] | None = None) -> list[str]:
    """Organizations whose closure was finalized (doc 20: explicit ``status = 'closed'``) and that
    are not under legal hold. Shared by the knowledge, customer (doc 15), webhook (doc 17) and
    invitation (doc 18) purges. ``organization_ids`` limits the result (final closure passes the
    one organization it is closing)."""
    q = select(OrganizationORM.id).where(OrganizationORM.status == "closed",
                                         OrganizationORM.legal_hold == False)  # noqa: E712
    if organization_ids is not None:
        q = q.where(OrganizationORM.id.in_(organization_ids))
    return list((await db.execute(q)).scalars().all())


async def purge_closed_organizations(db: AsyncSession, now: datetime | None = None,
                                     organization_ids: list[str] | None = None) -> dict:
    """Delete the knowledge of organizations closed for more than 30 days.

    Closed = suspended by a platform admin with a pending closure request
    (doc 13 §2.9). Only knowledge data is removed; billing, audit and
    security records are untouched.
    """
    orgs = await closed_organization_ids(db, now, organization_ids)
    summary = {"organizations": 0, "documents_deleted": 0, "documents_pending": 0}
    for org_id in orgs:
        doc_ids = (
            await db.execute(select(Document.id).where(
                Document.organization_id == org_id, Document.status != kp.DOC_DELETED))
        ).scalars().all()
        sources = (
            await db.execute(select(Source).where(Source.organization_id == org_id, Source.status != kp.SOURCE_DELETED))
        ).scalars().all()
        if not doc_ids and not sources:
            continue
        summary["organizations"] += 1
        for doc_id in doc_ids:
            doc = await lock_document(db, doc_id, org_id)
            if doc is None:
                continue
            await request_deletion(db, doc=doc, actor_user_id=None, reason="organization_closure")
            await db.commit()
            if await cleanup_document(db, doc_id) == kp.DOC_DELETED:
                summary["documents_deleted"] += 1
            else:
                summary["documents_pending"] += 1
        for src in sources:
            src.status = kp.SOURCE_DELETED
        record_audit(
            db, organization_id=org_id, actor_user_id=None, action="knowledge.organization_purged",
            resource_type="organization", resource_id=org_id, metadata={"documents": len(doc_ids)},
        )
        await db.commit()
    return summary


# ── Maintenance (Celery beat) ────────────────────────────────────────────────

async def reap_stale_jobs(db: AsyncSession, now: datetime | None = None) -> dict:
    """Recover jobs whose worker died, and re-send queued jobs whose message was lost.

    Re-sending is safe: a job runs only after an atomic queued→processing claim.
    """
    now = now or utc_now()
    stale_after = timedelta(seconds=kp.PROCESSING_TIMEOUT_SECONDS + kp.STALE_JOB_GRACE_SECONDS)
    stuck = (
        await db.execute(select(Job.id).where(Job.status == kp.JOB_PROCESSING, Job.started_at < now - stale_after))
    ).scalars().all()
    for job_id in stuck:
        outcome = await _fail(db, job_id, "processing_timeout", True)
        if outcome.retry_in:
            dispatch(job_id, countdown=outcome.retry_in)
    grace = timedelta(seconds=kp.STALE_JOB_GRACE_SECONDS)
    lost = (
        await db.execute(select(Job.id).where(
            Job.status == kp.JOB_QUEUED,
            func.coalesce(Job.next_retry_at, Job.created_at) < now - grace,
        ))
    ).scalars().all()
    for job_id in lost:
        dispatch(job_id)
    return {"timed_out": len(stuck), "redispatched": len(lost)}


async def retry_due_cleanups(db: AsyncSession, now: datetime | None = None) -> dict:
    now = now or utc_now()
    due = (
        await db.execute(select(Document.id).where(
            Document.status == kp.DOC_DELETING,
            or_(Document.next_cleanup_at.is_(None), Document.next_cleanup_at <= now),
        ))
    ).scalars().all()
    done = 0
    for doc_id in due:
        if await cleanup_document(db, doc_id) == kp.DOC_DELETED:
            done += 1
    return {"due": len(due), "deleted": done}


async def purge_stale_indexes(db: AsyncSession, now: datetime | None = None) -> dict:
    """Remove index builds that are not live: failed, canceled or replaced builds."""
    live = exists().where(Version.indexed_job_id == Job.id, Document.active_version_id == Version.id,
                          Document.id == Job.document_id)
    jobs = (
        await db.execute(
            select(Job.organization_id, Job.document_id, Job.id).where(
                Job.status.in_(kp.JOB_FINISHED), Job.index_purged_at.is_(None), ~live,
            )
        )
    ).all()
    legacy = (
        await db.execute(
            select(Version.organization_id, Version.document_id, Version.indexed_job_id)
            .join(Document, Document.id == Version.document_id)
            .where(
                Version.indexed_job_id.like(f"{kp.LEGACY_INDEX_PREFIX}%"),
                or_(Document.active_version_id.is_(None), Document.active_version_id != Version.id),
            )
        )
    ).all()
    purged = 0
    for org_id, doc_id, index_id in list(jobs) + list(legacy):
        if await purge_index_quietly(db, org_id, doc_id, index_id):
            purged += 1
    return {"candidates": len(jobs) + len(legacy), "purged": purged}


async def purge_expired_version_files(db: AsyncSession, now: datetime | None = None) -> dict:
    """Delete original files of versions replaced more than 30 days ago (metadata stays)."""
    now = now or utc_now()
    versions = (
        await db.execute(select(Version).where(
            Version.status == kp.VER_SUPERSEDED,
            Version.retain_until.is_not(None),
            Version.retain_until <= now,
            Version.file_deleted_at.is_(None),
        ))
    ).scalars().all()
    removed = 0
    for v in versions:
        try:
            storage_service.delete_document_object_strict(v.storage_provider, v.storage_key, v.storage_path)
        except OSError:
            logger.exception("knowledge.retention.file_delete_failed", extra={"version_id": v.id})
            continue
        v.file_deleted_at = now
        v.storage_path = v.storage_key = None
        removed += 1
    await db.commit()
    return {"expired": len(versions), "removed": removed}


# ── Stale builds: embedding or chunking configuration changed (doc 21, stage 8) ──

STALE_REBUILDS_PER_TICK = 20


def _current_signatures() -> tuple[str, str]:
    return vector_store.embedding_signature(), kp.current_chunking_config().signature


def _live_build_query(organization_id: str | None = None):
    """(document, live build job or None) for every searchable document. A legacy build
    (``legacy:*``) has no job row, so its job columns are NULL."""
    q = (
        select(Document, Job)
        .join(Version, Version.id == Document.active_version_id)
        .join(OrganizationORM, OrganizationORM.id == Document.organization_id)
        .outerjoin(Job, Job.id == Version.indexed_job_id)
        .where(
            Document.status == kp.DOC_INGESTED,
            OrganizationORM.status == "active",
            Version.indexed_job_id.is_not(None),
        )
    )
    if organization_id:
        q = q.where(Document.organization_id == organization_id)
    return q


def _staleness(build: Job | None, embedding_sig: str, chunking_sig: str) -> str | None:
    """``embedding`` (not searchable until rebuilt), ``chunking`` (still searchable) or None."""
    if build is None or build.embedding_signature != embedding_sig:
        return "embedding"
    if build.chunking_signature != chunking_sig:
        return "chunking"
    return None


def _rebuild_failed(last: Job | None, embedding_sig: str, chunking_sig: str) -> bool:
    """The latest attempt to rebuild with the current configuration failed: not re-queued
    automatically (an operator looks at it, then uses /retry or ``reindex-stale --include-failed``)."""
    return (
        last is not None and last.kind == kp.JOB_KIND_REINDEX and last.status == kp.JOB_FAILED
        and last.embedding_signature == embedding_sig and last.chunking_signature == chunking_sig
    )


async def _stale_candidates(db: AsyncSession, organization_id: str | None = None) -> list[dict]:
    embedding_sig, chunking_sig = _current_signatures()
    rows = (await db.execute(_live_build_query(organization_id))).all()
    out = []
    for doc, build in rows:
        kind = _staleness(build, embedding_sig, chunking_sig)
        if kind is None:
            continue
        last = await latest_job(db, doc.id)
        out.append({
            "document_id": doc.id,
            "organization_id": doc.organization_id,
            "stale": kind,
            "rebuilding": last is not None and last.status in kp.JOB_ACTIVE,
            "rebuild_failed": _rebuild_failed(last, embedding_sig, chunking_sig),
            "created_at": doc.created_at,
        })
    return out


async def stale_build_report(db: AsyncSession, organization_id: str | None = None) -> dict:
    """Per organization and in total: ``embedding_stale``, ``chunking_stale``, ``rebuilding``,
    ``rebuild_failed`` (documents whose live build was made with another configuration)."""
    embedding_sig, chunking_sig = _current_signatures()
    keys = ("embedding_stale", "chunking_stale", "rebuilding", "rebuild_failed")
    totals = dict.fromkeys(keys, 0)
    per_org: dict[str, dict] = {}
    for c in await _stale_candidates(db, organization_id):
        row = per_org.setdefault(c["organization_id"], dict.fromkeys(keys, 0))
        for key, hit in (
            (f"{c['stale']}_stale", True), ("rebuilding", c["rebuilding"]), ("rebuild_failed", c["rebuild_failed"]),
        ):
            if hit:
                row[key] += 1
                totals[key] += 1
    return {"embedding_signature": embedding_sig, "chunking_signature": chunking_sig,
            "totals": totals, "organizations": per_org}


async def queue_stale_rebuilds(
    db: AsyncSession,
    limit: int = STALE_REBUILDS_PER_TICK,
    organization_id: str | None = None,
    *,
    include_failed: bool = False,
    run_inline: bool = False,
) -> dict:
    """Start ``reindex`` jobs for documents whose live build is stale. Embedding-stale builds
    (unsearchable) come first, then chunking-stale ones (searchable until replaced). Reuses
    ``request_reindex``/``start_job``, so the one-active-job rule keeps it idempotent.
    ``run_inline`` runs each job now when no broker is configured (CLI, development)."""
    candidates = [
        c for c in await _stale_candidates(db, organization_id)
        if not c["rebuilding"] and (include_failed or not c["rebuild_failed"])
    ]
    candidates.sort(key=lambda c: (c["stale"] != "embedding", c["created_at"] or utc_now(), c["document_id"]))
    queued: list[str] = []
    for c in candidates[: max(0, int(limit))]:
        doc = await lock_document(db, c["document_id"], c["organization_id"])
        if doc is None or doc.status != kp.DOC_INGESTED:
            await db.rollback()
            continue
        try:
            job, created = await request_reindex(db, doc=doc, actor_user_id=None)
            await db.commit()
        except (KnowledgeError, IntegrityError):
            await db.rollback()
            continue
        if not created:
            continue
        queued.append(job.id)
        if not dispatch(job.id) and run_inline:
            await run_ingestion_job(db, job.id, allow_auto_retry=False)
    return {"queued": len(queued), "job_ids": queued, "candidates": len(candidates)}


async def _maintain_stale_builds(db: AsyncSession, now: datetime | None = None) -> dict:
    result = await queue_stale_rebuilds(db, STALE_REBUILDS_PER_TICK)
    report = await stale_build_report(db)
    logger.info("knowledge.stale_builds", extra={**report["totals"], "queued": result["queued"]})
    return {"queued": result["queued"], **report["totals"]}


async def run_maintenance(db: AsyncSession, now: datetime | None = None) -> dict:
    results: dict = {}
    for name, step in (
        ("stale_jobs", reap_stale_jobs),
        ("cleanups", retry_due_cleanups),
        ("stale_indexes", purge_stale_indexes),
        ("version_files", purge_expired_version_files),
        ("closed_organizations", purge_closed_organizations),
        ("stale_builds", _maintain_stale_builds),
    ):
        try:
            results[name] = await step(db, now)
        except Exception:
            await db.rollback()
            logger.exception("knowledge.maintenance.step_failed", extra={"step": name})
            results[name] = "error"
    return results


# ── Development seed ─────────────────────────────────────────────────────────

async def seed_sample_documents(db: AsyncSession, organization_id: str, actor_user_id: str | None) -> dict:
    """Load the bundled sample docs through the normal pipeline (dev only)."""
    source = await get_or_create_default_source(db, organization_id)
    created, skipped, results = [], [], {}
    for path in sorted(rag_service.DOCS_DIR.glob("*.txt")):
        content = path.read_bytes()
        try:
            doc, version = await create_document(
                db, organization_id=organization_id, environment="production", source_id=source.id,
                filename=path.name, content_type="text/plain", content=content, ext=".txt",
                actor_user_id=actor_user_id,
            )
        except KnowledgeError:
            skipped.append(path.name)
            continue
        job, _ = await start_job(db, doc=doc, version=version, kind=kp.JOB_KIND_INGEST, actor_user_id=actor_user_id)
        await db.commit()
        outcome = await run_ingestion_job(db, job.id, allow_auto_retry=False)
        created.append(path.name)
        results[path.name] = outcome.status
    return {"ingested": sum(1 for s in results.values() if s == kp.JOB_COMPLETED),
            "sources": created, "skipped": skipped, "results": results}

