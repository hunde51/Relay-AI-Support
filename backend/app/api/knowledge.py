"""Developer-portal knowledge base API (doc 13).

Reads: any active member (viewers included). Writes: ``knowledge:write``
(admins and developers). The organization always comes from the
authenticated user; client-supplied organization ids are ignored.
"""
import logging
from typing import Literal, Optional

from fastapi import APIRouter, Body, Depends, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel
from sqlalchemy import Integer, cast, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import require_permission, require_portal_user
from app.core import knowledge_policy as kp
from app.core.config import settings
from app.core.errors import api_error
from app.core.rbac import Permission
from app.db.database import get_db
from app.db.models import (
    KnowledgeChunkORM,
    KnowledgeDocumentORM,
    KnowledgeDocumentVersionORM,
    KnowledgeIngestionJobORM,
    KnowledgeSourceORM,
)
from app.services import knowledge_service as ks
from app.services import rag_service, storage_service
from app.services.billing_service import check_knowledge_doc_limit
from app.services.organization_service import lock_organization

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/knowledge", tags=["knowledge"])


class SearchRequest(kp.KnowledgeSearchParams):
    environment: Literal["test", "production"] = "production"


class SourceCreateRequest(BaseModel):
    name: str
    source_type: str = kp.SOURCE_FILE_UPLOAD


def _http(exc: ks.KnowledgeError) -> HTTPException:
    return HTTPException(status_code=exc.status_code, detail={"code": exc.code, "message": exc.message, **exc.extra})


# ── Sources ──────────────────────────────────────────────────────────────────


@router.get("/sources")
async def list_sources(
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_portal_user),
):
    org_id = current_user["organization_id"]
    result = await db.execute(
        select(KnowledgeSourceORM)
        .where(KnowledgeSourceORM.organization_id == org_id, KnowledgeSourceORM.status != kp.SOURCE_DELETED)
        .order_by(KnowledgeSourceORM.created_at.desc())
    )
    return [
        {"id": s.id, "name": s.name, "source_type": s.source_type, "status": s.status, "created_at": s.created_at}
        for s in result.scalars().all()
    ]


@router.post("/sources", status_code=201)
async def create_source(
    request: Request,
    name: Optional[str] = Query(None),
    source_type: Optional[str] = Query(None),
    body: Optional[SourceCreateRequest] = Body(None),
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_permission(Permission.KNOWLEDGE_WRITE)),
):
    resolved_name = ((body.name if body else name) or "").strip()
    raw_type = body.source_type if body else source_type
    if not resolved_name:
        raise api_error(request, 422, "invalid_source_name", "Source name is required", {"name": "required"})
    if len(resolved_name) > 100:
        raise api_error(request, 422, "invalid_source_name", "Source name must be at most 100 characters",
                        {"name": "too_long"})
    resolved_type, err = kp.normalize_source_type(raw_type)
    if err == "source_type_not_available":
        raise api_error(request, 422, err, "This source type is not available yet. Upload files instead.",
                        {"source_type": err})
    if err:
        raise api_error(request, 422, err, f"Source type must be one of: {', '.join(kp.SOURCE_TYPES_ENABLED)}.",
                        {"source_type": err})

    org_id = current_user["organization_id"]
    taken = (
        await db.execute(select(KnowledgeSourceORM.id).where(
            KnowledgeSourceORM.organization_id == org_id,
            KnowledgeSourceORM.name == resolved_name,
            KnowledgeSourceORM.status != kp.SOURCE_DELETED,
        ))
    ).first()
    if taken:
        raise api_error(request, 409, "source_name_taken", "A source with this name already exists.", {"name": "taken"})
    s = KnowledgeSourceORM(organization_id=org_id, name=resolved_name, source_type=resolved_type)
    db.add(s)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise api_error(request, 409, "source_name_taken", "A source with this name already exists.", {"name": "taken"})
    await db.refresh(s)
    return {"id": s.id, "name": s.name, "source_type": s.source_type, "status": s.status}


@router.delete("/sources/{source_id}", status_code=204)
async def delete_source(
    source_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_permission(Permission.KNOWLEDGE_WRITE)),
):
    org_id = current_user["organization_id"]
    src = await ks.get_live_source(db, source_id, org_id)
    if not src:
        raise HTTPException(status_code=404, detail="Source not found")
    if await ks.delete_source(db, source=src, actor_user_id=current_user.get("user_id")):
        return Response(status_code=204)
    return JSONResponse(status_code=202, content={
        "id": source_id, "status": kp.SOURCE_DELETED,
        "message": "The source was removed. Some documents are still being cleaned up; this is retried automatically.",
    })


# ── Documents ─────────────────────────────────────────────────────────────────


@router.get("/documents")
async def list_documents(
    environment: Optional[str] = Query(None, pattern="^(test|production)$"),
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_portal_user),
):
    org_id = current_user["organization_id"]
    q = select(KnowledgeDocumentORM).where(
        KnowledgeDocumentORM.organization_id == org_id,
        KnowledgeDocumentORM.status != kp.DOC_DELETED,
    )
    if environment:
        q = q.where(KnowledgeDocumentORM.environment == environment)
    docs = (await db.execute(q.order_by(KnowledgeDocumentORM.created_at.desc()))).scalars().all()
    latest = await ks.latest_versions(db, [d.id for d in docs])
    return [_fmt_doc(d, latest.get(d.id)) for d in docs]


async def _read_upload(file: UploadFile) -> tuple[bytes, str]:
    content = await file.read()
    ext = storage_service.validate_upload(file.filename, file.content_type, len(content))
    # Enforce declared-vs-actual content agreement (magic bytes + UTF-8)
    storage_service.validate_content_signature(ext, file.content_type, content)
    return content, ext


@router.post("/documents/upload", status_code=201)
async def upload_document(
    file: UploadFile = File(...),
    source_id: Optional[str] = None,
    # Data environment: test documents are only searchable by test API keys
    # and test tickets; production never sees them (doc 12).
    environment: str = Query("production", pattern="^(test|production)$"),
    # Doc 21, D5: start processing right away (same job path as POST /ingest). The default
    # keeps the old contract: upload only, ingest separately.
    ingest: bool = False,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_permission(Permission.KNOWLEDGE_WRITE)),
):
    org_id = current_user["organization_id"]
    # Fast 402 before reading the upload (unlocked, advisory).
    await check_knowledge_doc_limit(db, org_id)
    content, ext = await _read_upload(file)

    # Doc 19: serialise uploads of this organization and re-count right before the insert, so
    # concurrent uploads can't pass the limit. Both environments count; new versions of a
    # document (POST /documents/{id}/versions) don't. Taken before the default source is
    # resolved, so parallel first uploads also create that source once.
    await lock_organization(db, org_id)
    await check_knowledge_doc_limit(db, org_id)

    if source_id:
        src = await ks.get_live_source(db, source_id, org_id)
        if not src:
            raise HTTPException(status_code=404, detail="Source not found")
    else:
        src = await ks.get_or_create_default_source(db, org_id)

    version = None
    try:
        doc, version = await ks.create_document(
            db, organization_id=org_id, environment=environment, source_id=src.id,
            filename=file.filename, content_type=file.content_type, content=content, ext=ext,
            actor_user_id=current_user.get("user_id"),
        )
        await db.commit()
    except ks.KnowledgeError as exc:
        await db.rollback()
        ks.discard_version_file(version)
        raise _http(exc)
    except IntegrityError:
        # Concurrent upload of the same content in this workspace.
        await db.rollback()
        ks.discard_version_file(version)
        raise HTTPException(status_code=409, detail={
            "code": "duplicate_document", "message": kp.error_message("duplicate_document"),
        })
    except Exception:
        # Roll back the DB row AND remove the orphaned file
        await db.rollback()
        ks.discard_version_file(version)
        raise
    await db.refresh(doc)
    if not ingest:
        return _fmt_doc(doc, version)

    # The document exists whatever happens next; a failed start leaves it uploaded, and
    # POST /ingest or /retry works as before.
    locked = await ks.lock_document(db, doc.id, org_id)
    job, created = await ks.start_job(
        db, doc=locked, version=version, kind=kp.JOB_KIND_INGEST, actor_user_id=current_user.get("user_id"),
    )
    job_id = job.id
    await db.commit()
    queued = await _run_or_dispatch(db, job_id) if created else False
    doc = await _get_doc_or_404(db, doc.id, org_id, fresh=True)
    job = await db.get(KnowledgeIngestionJobORM, job_id, populate_existing=True)
    return {
        **_fmt_doc(doc, await ks.latest_version(db, doc.id)),
        "job": _fmt_job(job) if job else None,
        "task_queued": queued,
    }


@router.get("/documents/{document_id}")
async def get_document(
    document_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_portal_user),
):
    doc = await _get_doc_or_404(db, document_id, current_user["organization_id"])
    return _fmt_doc(doc, await ks.latest_version(db, doc.id))


@router.get("/documents/{document_id}/versions")
async def list_versions(
    document_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_portal_user),
):
    doc = await _get_doc_or_404(db, document_id, current_user["organization_id"])
    rows = (
        await db.execute(
            select(KnowledgeDocumentVersionORM)
            .where(KnowledgeDocumentVersionORM.document_id == doc.id,
                   KnowledgeDocumentVersionORM.organization_id == doc.organization_id)
            .order_by(KnowledgeDocumentVersionORM.version_number.desc())
        )
    ).scalars().all()
    return [_fmt_version(v, doc.active_version_id) for v in rows]


@router.post("/documents/{document_id}/versions", status_code=202)
async def replace_document(
    document_id: str,
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_permission(Permission.KNOWLEDGE_WRITE)),
):
    """Upload a new version. The current version stays searchable until the new one is published."""
    org_id = current_user["organization_id"]
    content, ext = await _read_upload(file)
    doc = await ks.lock_document(db, document_id, org_id)
    if doc is None or doc.status == kp.DOC_DELETED:
        raise HTTPException(status_code=404, detail="Document not found")
    version = None
    try:
        version = await ks.create_replacement_version(
            db, doc=doc, filename=file.filename, content_type=file.content_type, content=content, ext=ext,
            actor_user_id=current_user.get("user_id"),
        )
        job, _ = await ks.start_job(db, doc=doc, version=version, kind=kp.JOB_KIND_INGEST,
                                    actor_user_id=current_user.get("user_id"))
        job_id, version_id = job.id, version.id
        await db.commit()
    except ks.KnowledgeError as exc:
        await db.rollback()
        ks.discard_version_file(version)
        raise _http(exc)
    except IntegrityError:
        await db.rollback()
        ks.discard_version_file(version)
        raise HTTPException(status_code=409, detail={
            "code": "processing_in_progress",
            "message": "This document is already being processed. Cancel it or wait for it to finish.",
        })
    queued = await _run_or_dispatch(db, job_id)
    doc = await _get_doc_or_404(db, document_id, org_id, fresh=True)
    version = await db.get(KnowledgeDocumentVersionORM, version_id, populate_existing=True)
    job = await db.get(KnowledgeIngestionJobORM, job_id, populate_existing=True)
    return {
        "document": _fmt_doc(doc, version),
        "version": _fmt_version(version, doc.active_version_id),
        "job": _fmt_job(job) if job else None,
        "task_queued": queued,
    }


async def _run_or_dispatch(db: AsyncSession, job_id: str) -> bool:
    """Send the job to the worker; without a broker run it now (dev and tests)."""
    if ks.dispatch(job_id):
        return True
    await ks.run_ingestion_job(db, job_id, allow_auto_retry=False)
    return False


async def _job_endpoint(db: AsyncSession, request: Request, org_id: str, document_id: str, action) -> dict:
    doc = await ks.lock_document(db, document_id, org_id)
    if doc is None or doc.status == kp.DOC_DELETED:
        raise HTTPException(status_code=404, detail="Document not found")
    try:
        job, created = await action(doc)
        job_id = job.id if job else None
        await db.commit()
    except ks.KnowledgeError as exc:
        await db.rollback()
        raise _http(exc)
    except IntegrityError:
        # Lost a race with a concurrent request: return the job that won.
        await db.rollback()
        job = await ks.active_job(db, document_id)
        job_id, created = (job.id if job else None), False
    queued = False
    if job_id and created:
        queued = await _run_or_dispatch(db, job_id)
    doc = await _get_doc_or_404(db, document_id, org_id, fresh=True)
    job = await db.get(KnowledgeIngestionJobORM, job_id, populate_existing=True) if job_id else None
    out = {
        "document_id": doc.id,
        "status": doc.status,
        "job_id": job_id,
        "job": _fmt_job(job) if job else None,
        "task_queued": queued,
        "already_active": bool(job_id) and not created,
        "document": _fmt_doc(doc, await ks.latest_version(db, doc.id)),
    }
    if job_id is None:
        out["skipped"] = True
    return out


@router.post("/documents/{document_id}/ingest")
async def ingest_document(
    document_id: str,
    request: Request,
    force: bool = False,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_permission(Permission.KNOWLEDGE_WRITE)),
):
    """Process the newest version. ``force=true`` on an ingested document re-indexes it."""
    actor = current_user.get("user_id")
    return await _job_endpoint(
        db, request, current_user["organization_id"], document_id,
        lambda doc: ks.request_ingest(db, doc=doc, force=force, actor_user_id=actor),
    )


@router.post("/documents/{document_id}/reindex")
async def reindex_document(
    document_id: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_permission(Permission.KNOWLEDGE_WRITE)),
):
    actor = current_user.get("user_id")
    return await _job_endpoint(
        db, request, current_user["organization_id"], document_id,
        lambda doc: ks.request_reindex(db, doc=doc, actor_user_id=actor),
    )


@router.post("/documents/{document_id}/retry")
async def retry_document(
    document_id: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_permission(Permission.KNOWLEDGE_WRITE)),
):
    actor = current_user.get("user_id")
    return await _job_endpoint(
        db, request, current_user["organization_id"], document_id,
        lambda doc: ks.request_retry(db, doc=doc, actor_user_id=actor),
    )


@router.post("/documents/{document_id}/jobs/{job_id}/cancel")
async def cancel_ingestion_job(
    document_id: str,
    job_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_permission(Permission.KNOWLEDGE_WRITE)),
):
    org_id = current_user["organization_id"]
    doc = await ks.lock_document(db, document_id, org_id)
    if doc is None or doc.status == kp.DOC_DELETED:
        raise HTTPException(status_code=404, detail="Document not found")
    try:
        job = await ks.cancel_job(db, doc=doc, job_id=job_id)
        await db.commit()
    except ks.KnowledgeError as exc:
        await db.rollback()
        raise _http(exc)
    job = await db.get(KnowledgeIngestionJobORM, job.id, populate_existing=True)
    return _fmt_job(job)


@router.delete("/documents/{document_id}", status_code=204)
async def delete_document(
    document_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_permission(Permission.KNOWLEDGE_WRITE)),
):
    """204 once everything is removed; 202 while cleanup is still being retried."""
    doc = await ks.lock_document(db, document_id, current_user["organization_id"])
    if doc is None:
        raise HTTPException(status_code=404, detail="Document not found")
    status = await ks.delete_document(db, doc=doc, actor_user_id=current_user.get("user_id"))
    if status == kp.DOC_DELETED:
        return Response(status_code=204)
    return JSONResponse(status_code=202, content={
        "id": document_id,
        "status": kp.DOC_DELETING,
        "message": "Deletion is in progress. The document is no longer searchable; remaining cleanup is retried automatically.",
    })


# ── Search ────────────────────────────────────────────────────────────────────


@router.post("/search")
async def search_knowledge(
    body: SearchRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_portal_user),
):
    org_id = current_user["organization_id"]
    if body.source_id and not await ks.get_live_source(db, body.source_id, org_id):
        raise HTTPException(status_code=404, detail="Source not found")
    try:
        results = await rag_service.search_knowledge(
            body.query, body.top_k, organization_id=org_id, environment=body.environment,
            db=db, source_id=body.source_id,
        )
    except ValueError as exc:
        raise api_error(request, 422, "invalid_search", str(exc))
    except Exception:
        logger.exception("knowledge.search.failed")
        raise api_error(request, 503, "search_unavailable", "Search is temporarily unavailable. Please try again.")
    return {"query": body.query, "results": results}


@router.get("/documents/{document_id}/jobs")
async def list_ingestion_jobs(
    document_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_portal_user),
):
    org_id = current_user["organization_id"]
    await _get_doc_or_404(db, document_id, org_id)
    result = await db.execute(
        select(KnowledgeIngestionJobORM)
        .where(
            KnowledgeIngestionJobORM.document_id == document_id,
            KnowledgeIngestionJobORM.organization_id == org_id,
        )
        .order_by(KnowledgeIngestionJobORM.created_at.desc())
    )
    return [_fmt_job(j) for j in result.scalars().all()]


@router.get("/documents/{document_id}/chunks")
async def list_chunks(
    document_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_portal_user),
):
    """Chunks of the live index of the active version."""
    org_id = current_user["organization_id"]
    doc = await _get_doc_or_404(db, document_id, org_id)
    if not doc.active_version_id:
        return []
    version = await db.get(KnowledgeDocumentVersionORM, doc.active_version_id)
    if version is None or not version.indexed_job_id:
        return []
    result = await db.execute(
        select(KnowledgeChunkORM)
        .where(
            KnowledgeChunkORM.document_id == document_id,
            KnowledgeChunkORM.organization_id == org_id,
            KnowledgeChunkORM.index_id == version.indexed_job_id,
        )
        .order_by(cast(KnowledgeChunkORM.chunk_index, Integer))
    )
    return [
        {
            "id": c.id,
            "version_id": c.version_id,
            "chunk_index": c.chunk_index,
            "content": c.content,
            **_chunk_position(c),
            "content_hash": c.content_hash,
            "created_at": c.created_at,
        }
        for c in result.scalars().all()
    ]


def _chunk_position(chunk) -> dict:
    """Doc 21: offsets, pages and the token estimate (ceil(chars / 4), an approximation for
    sizing and display only). ``token_count`` is deprecated: same value, kept as a string for
    existing clients."""
    meta = chunk.metadata_json or {}
    estimate = meta.get("token_estimate")
    if estimate is None and str(chunk.token_count or "").isdigit():
        estimate = int(chunk.token_count)
    return {
        "token_estimate": estimate,
        "token_count": chunk.token_count,
        "char_start": meta.get("char_start"),
        "char_end": meta.get("char_end"),
        "page_start": meta.get("page_start"),
        "page_end": meta.get("page_end"),
    }


@router.get("/chunks/{chunk_id}")
async def get_chunk(
    chunk_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_portal_user),
):
    org_id = current_user["organization_id"]
    result = await db.execute(
        select(KnowledgeChunkORM).where(
            KnowledgeChunkORM.id == chunk_id,
            KnowledgeChunkORM.organization_id == org_id,
        )
    )
    chunk = result.scalar_one_or_none()
    if not chunk:
        raise HTTPException(status_code=404, detail="Chunk not found")
    return {
        "id": chunk.id,
        "document_id": chunk.document_id,
        "version_id": chunk.version_id,
        "chunk_index": chunk.chunk_index,
        "content": chunk.content,
        "content_hash": chunk.content_hash,
        **_chunk_position(chunk),
        "embedding_id": chunk.embedding_id,
        "metadata": chunk.metadata_json,
        "created_at": chunk.created_at,
    }


@router.post("/ingest-docs")
async def ingest_sample_docs(
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_permission(Permission.KNOWLEDGE_WRITE)),
):
    """Seed sample documents — development/test only.

    Gated by ENVIRONMENT: never available in production or staging.
    """
    if settings.ENVIRONMENT.lower() in ("production", "staging"):
        raise HTTPException(status_code=404, detail="Not found")
    return await ks.seed_sample_documents(db, current_user["organization_id"], current_user.get("user_id"))


# ── Helpers ───────────────────────────────────────────────────────────────────


async def _get_doc_or_404(
    db: AsyncSession, document_id: str, organization_id: str, *, fresh: bool = False,
) -> KnowledgeDocumentORM:
    q = select(KnowledgeDocumentORM).where(
        KnowledgeDocumentORM.id == document_id,
        KnowledgeDocumentORM.organization_id == organization_id,
        KnowledgeDocumentORM.status != kp.DOC_DELETED,
    )
    if fresh:
        q = q.execution_options(populate_existing=True)
    doc = (await db.execute(q)).scalar_one_or_none()
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found")
    return doc


def _fmt_version(v: KnowledgeDocumentVersionORM | None, active_version_id: str | None) -> dict | None:
    if v is None:
        return None
    return {
        "id": v.id,
        "version_number": v.version_number,
        "status": v.status,
        "is_active": v.id == active_version_id,
        "original_filename": v.original_filename,
        "content_type": v.content_type,
        "file_size_bytes": v.file_size_bytes,
        "checksum": v.checksum,
        "chunk_count": v.chunk_count,
        "error_code": v.error_code,
        "error_message": v.error_message,
        "created_at": v.created_at,
        "published_at": v.published_at,
        "superseded_at": v.superseded_at,
        "retain_until": v.retain_until,
        "file_available": v.file_deleted_at is None and bool(v.storage_key or v.storage_path),
    }


def _fmt_job(j: KnowledgeIngestionJobORM) -> dict:
    return {
        "id": j.id,
        "document_id": j.document_id,
        "version_id": j.version_id,
        "kind": j.kind,
        "status": j.status,
        "chunks_created": j.chunks_created,
        "error_code": j.error_code,
        "error": j.error,
        "attempts": j.attempts,
        "auto_retries": j.auto_retries,
        "next_retry_at": j.next_retry_at,
        "cancel_requested": j.cancel_requested_at is not None,
        "started_at": j.started_at,
        "completed_at": j.completed_at,
        "created_at": j.created_at,
    }


def _fmt_doc(d: KnowledgeDocumentORM, latest: KnowledgeDocumentVersionORM | None = None) -> dict:
    return {
        "id": d.id,
        "title": d.title,
        "content_type": d.content_type,
        "status": d.status,
        "checksum": d.checksum,
        "file_size_bytes": d.file_size_bytes,
        "storage_provider": d.storage_provider or "local",
        "error_code": d.error_code,
        "error_message": d.error_message,
        "source_id": d.source_id,
        "organization_id": d.organization_id,
        "environment": d.environment or "production",
        "active_version_id": d.active_version_id,
        "latest_version": _fmt_version(latest, d.active_version_id),
        "deletion_requested_at": d.deletion_requested_at,
        "created_at": d.created_at,
        "updated_at": d.updated_at,
    }
