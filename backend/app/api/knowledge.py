from datetime import UTC, datetime
import hashlib
from typing import Literal, Optional

from fastapi import APIRouter, Body, Depends, File, HTTPException, Query, UploadFile
from pydantic import BaseModel
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import require_permission, require_portal_user
from app.core.rbac import Permission
from app.core.config import settings
from app.db.database import get_db
from app.db.models import (
    KnowledgeChunkORM,
    KnowledgeDocumentORM,
    KnowledgeIngestionJobORM,
    KnowledgeSourceORM,
)
from app.services import rag_service, storage_service
from app.services.billing_service import check_knowledge_doc_limit

router = APIRouter(prefix="/knowledge", tags=["knowledge"])



class SearchRequest(BaseModel):
    query: str
    top_k: int = 4
    environment: Literal["test", "production"] = "production"


class SourceCreateRequest(BaseModel):
    name: str
    source_type: str = "manual_upload"


# ── Sources ──────────────────────────────────────────────────────────────────


@router.get("/sources")
async def list_sources(
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_portal_user),
):
    org_id = current_user["organization_id"]
    result = await db.execute(
        select(KnowledgeSourceORM)
        .where(KnowledgeSourceORM.organization_id == org_id)
        .order_by(KnowledgeSourceORM.created_at.desc())
    )
    sources = result.scalars().all()
    return [
        {
            "id": s.id,
            "name": s.name,
            "source_type": s.source_type,
            "status": s.status,
            "created_at": s.created_at,
        }
        for s in sources
    ]


@router.post("/sources", status_code=201)
async def create_source(
    name: Optional[str] = Query(None),
    source_type: str = Query("manual_upload"),
    body: Optional[SourceCreateRequest] = Body(None),
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_permission(Permission.KNOWLEDGE_WRITE)),
):
    resolved_name = (body.name if body else name) or ""
    resolved_type = body.source_type if body else source_type
    if not resolved_name.strip():
        raise HTTPException(status_code=422, detail="Source name is required")

    org_id = current_user["organization_id"]
    s = KnowledgeSourceORM(
        organization_id=org_id,
        name=resolved_name.strip(),
        source_type=resolved_type,
    )
    db.add(s)
    await db.commit()
    await db.refresh(s)
    return {"id": s.id, "name": s.name, "source_type": s.source_type, "status": s.status}


@router.delete("/sources/{source_id}", status_code=204)
async def delete_source(
    source_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_permission(Permission.KNOWLEDGE_WRITE)),
):
    org_id = current_user["organization_id"]
    res = await db.execute(
        select(KnowledgeSourceORM).where(
            KnowledgeSourceORM.id == source_id,
            KnowledgeSourceORM.organization_id == org_id,
        )
    )
    src = res.scalar_one_or_none()
    if not src:
        raise HTTPException(status_code=404, detail="Source not found")

    docs_res = await db.execute(
        select(KnowledgeDocumentORM).where(
            KnowledgeDocumentORM.source_id == source_id,
            KnowledgeDocumentORM.organization_id == org_id,
        )
    )
    for doc in docs_res.scalars().all():
        await _delete_document_data(db, doc)

    await db.delete(src)
    await db.commit()


# ── Documents ─────────────────────────────────────────────────────────────────


@router.get("/documents")
async def list_documents(
    environment: Optional[str] = Query(None, pattern="^(test|production)$"),
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_portal_user),
):
    org_id = current_user["organization_id"]
    q = select(KnowledgeDocumentORM).where(KnowledgeDocumentORM.organization_id == org_id)
    if environment:
        q = q.where(KnowledgeDocumentORM.environment == environment)
    result = await db.execute(q.order_by(KnowledgeDocumentORM.created_at.desc()))
    docs = result.scalars().all()
    return [_fmt_doc(d) for d in docs]


@router.post("/documents/upload", status_code=201)
async def upload_document(
    file: UploadFile = File(...),
    source_id: Optional[str] = None,
    # Data environment: test documents are only searchable by test API keys
    # and test tickets; production never sees them (doc 12).
    environment: str = Query("production", pattern="^(test|production)$"),
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_permission(Permission.KNOWLEDGE_WRITE)),
):
    org_id = current_user["organization_id"]
    await check_knowledge_doc_limit(db, org_id)

    content = await file.read()
    ext = storage_service.validate_upload(file.filename, file.content_type, len(content))
    # Enforce declared-vs-actual content agreement (magic bytes + UTF-8)
    storage_service.validate_content_signature(ext, file.content_type, content)
    checksum = hashlib.sha256(content).hexdigest()

    # Reject duplicate content within this org (upload-time dedup)
    dup = (
        await db.execute(
            select(KnowledgeDocumentORM)
            .where(
                KnowledgeDocumentORM.organization_id == org_id,
                KnowledgeDocumentORM.environment == environment,
                KnowledgeDocumentORM.checksum == checksum,
            )
            .limit(1)
        )
    ).scalar_one_or_none()
    if dup:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "duplicate_document",
                "message": "A document with identical content already exists in this workspace.",
                "existing_document_id": dup.id,
            },
        )

    if not source_id:
        existing_default = (
            await db.execute(
                select(KnowledgeSourceORM)
                .where(
                    KnowledgeSourceORM.organization_id == org_id,
                    KnowledgeSourceORM.name == "Uploads",
                )
                .limit(1)
            )
        ).scalar_one_or_none()
        if existing_default:
            source_id = existing_default.id
        else:
            src = KnowledgeSourceORM(
                organization_id=org_id,
                name="Uploads",
                source_type="manual_upload",
            )
            db.add(src)
            await db.flush()
            source_id = src.id
    else:
        src_result = await db.execute(
            select(KnowledgeSourceORM).where(
                KnowledgeSourceORM.id == source_id,
                KnowledgeSourceORM.organization_id == org_id,
            )
        )
        src = src_result.scalar_one_or_none()
        if not src:
            raise HTTPException(status_code=404, detail="Source not found")

    doc = KnowledgeDocumentORM(
        organization_id=org_id,
        source_id=source_id,
        title=file.filename or "Untitled",
        content_type=file.content_type or "text/plain",
        file_size_bytes=len(content),
        checksum=checksum,
        status="pending",
        environment=environment,
    )
    db.add(doc)
    await db.flush()

    provider, storage_key, storage_path = storage_service.save_document_bytes(
        org_id, doc.id, ext, content
    )
    try:
        doc.storage_provider = provider
        doc.storage_key = storage_key
        doc.storage_path = storage_path
        await db.commit()
    except Exception:
        # Roll back the DB row AND remove the orphaned disk file
        await db.rollback()
        storage_service.delete_document_object(provider, storage_key, storage_path)
        raise
    await db.refresh(doc)
    return _fmt_doc(doc)


@router.get("/documents/{document_id}")
async def get_document(
    document_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_portal_user),
):
    doc = await _get_doc_or_404(db, document_id, current_user["organization_id"])
    return _fmt_doc(doc)


@router.post("/documents/{document_id}/ingest")
async def ingest_document(
    document_id: str,
    force: bool = False,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_permission(Permission.KNOWLEDGE_WRITE)),
):
    org_id = current_user["organization_id"]
    doc = await _get_doc_or_404(db, document_id, org_id)

    if doc.checksum and not force:
        existing = await db.execute(
            select(KnowledgeDocumentORM).where(
                KnowledgeDocumentORM.organization_id == org_id,
                KnowledgeDocumentORM.source_id == doc.source_id,
                KnowledgeDocumentORM.checksum == doc.checksum,
                KnowledgeDocumentORM.status == "ingested",
                KnowledgeDocumentORM.id != doc.id,
            ).limit(1)
        )
        if existing.scalar_one_or_none():
            doc.status = "ingested"
            doc.error_message = None
            await db.commit()
            return {"document_id": document_id, "status": "ingested", "skipped": True}

    now = datetime.now(UTC).replace(tzinfo=None)
    job = KnowledgeIngestionJobORM(
        organization_id=doc.organization_id,
        document_id=document_id,
        status="queued" if settings.REDIS_URL else "running",
        started_at=now if not settings.REDIS_URL else None,
    )
    db.add(job)
    doc.status = "queued" if settings.REDIS_URL else "ingesting"
    doc.error_message = None
    await db.flush()

    if settings.REDIS_URL:
        from app.background.tasks import process_document_ingestion_task

        await db.commit()
        try:
            process_document_ingestion_task.delay(job.id)
            return {
                "document_id": document_id,
                "status": job.status,
                "job_id": job.id,
                "task_queued": True,
            }
        except Exception:
            doc.status = "ingesting"
            job.status = "running"
            job.started_at = now
            await db.commit()

    source_name = ""
    if doc.source_id:
        src_result = await db.execute(
            select(KnowledgeSourceORM).where(
                KnowledgeSourceORM.id == doc.source_id,
                KnowledgeSourceORM.organization_id == org_id,
            )
        )
        src = src_result.scalar_one_or_none()
        source_name = src.name if src else ""

    try:
        doc.status = "ingesting"
        result = await rag_service.ingest_document_file(
            db,
            doc.storage_path,
            doc.title,
            doc.id,
            doc.organization_id,
            source_name,
            force=force,
            environment=doc.environment,
        )
        doc.status = "ingested"
        doc.error_message = None
        job.status = "completed"
        job.completed_at = datetime.now(UTC).replace(tzinfo=None)
        job.chunks_created = result.get("ingested", 0)
        job.metadata_json = result
    except Exception as e:
        doc.status = "failed"
        doc.error_message = str(e)
        job.status = "failed"
        job.error = str(e)
        job.completed_at = datetime.now(UTC).replace(tzinfo=None)

    await db.commit()
    return {"document_id": document_id, "status": doc.status, "job_id": job.id}


@router.delete("/documents/{document_id}", status_code=204)
async def delete_document(
    document_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_permission(Permission.KNOWLEDGE_WRITE)),
):
    doc = await _get_doc_or_404(db, document_id, current_user["organization_id"])
    await _delete_document_data(db, doc)
    await db.commit()


# ── Search ────────────────────────────────────────────────────────────────────


@router.post("/search")
async def search_knowledge(
    body: SearchRequest,
    current_user: dict = Depends(require_portal_user),
):
    org_id = current_user["organization_id"]
    results = await rag_service.search_knowledge(
        body.query, body.top_k, organization_id=org_id, environment=body.environment
    )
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
    jobs = result.scalars().all()
    return [
        {
            "id": j.id,
            "document_id": j.document_id,
            "status": j.status,
            "chunks_created": j.chunks_created,
            "error": j.error,
            "started_at": j.started_at,
            "completed_at": j.completed_at,
            "created_at": j.created_at,
        }
        for j in jobs
    ]


@router.get("/documents/{document_id}/chunks")
async def list_chunks(
    document_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_portal_user),
):
    org_id = current_user["organization_id"]
    await _get_doc_or_404(db, document_id, org_id)
    result = await db.execute(
        select(KnowledgeChunkORM)
        .where(
            KnowledgeChunkORM.document_id == document_id,
            KnowledgeChunkORM.organization_id == org_id,
        )
        .order_by(KnowledgeChunkORM.chunk_index)
    )
    chunks = result.scalars().all()
    return [
        {
            "id": c.id,
            "chunk_index": c.chunk_index,
            "content": c.content,
            "token_count": c.token_count,
            "content_hash": c.content_hash,
            "created_at": c.created_at,
        }
        for c in chunks
    ]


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
        "chunk_index": chunk.chunk_index,
        "content": chunk.content,
        "content_hash": chunk.content_hash,
        "token_count": chunk.token_count,
        "embedding_id": chunk.embedding_id,
        "metadata": chunk.metadata_json,
        "created_at": chunk.created_at,
    }


@router.post("/ingest-docs")
async def ingest_sample_docs(
    current_user: dict = Depends(require_permission(Permission.KNOWLEDGE_WRITE)),
):
    """Seed sample documents — development/test only.

    Gated by ENVIRONMENT: never available in production or staging.
    """
    if settings.ENVIRONMENT.lower() in ("production", "staging"):
        raise HTTPException(status_code=404, detail="Not found")
    return await rag_service.ingest_documents(organization_id=current_user["organization_id"])


# ── Helpers ───────────────────────────────────────────────────────────────────


async def _get_doc_or_404(
    db: AsyncSession, document_id: str, organization_id: str
) -> KnowledgeDocumentORM:
    result = await db.execute(
        select(KnowledgeDocumentORM).where(
            KnowledgeDocumentORM.id == document_id,
            KnowledgeDocumentORM.organization_id == organization_id,
        )
    )
    doc = result.scalar_one_or_none()
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found")
    return doc


async def _delete_document_data(db: AsyncSession, doc: KnowledgeDocumentORM) -> None:
    await rag_service.delete_document_vectors(doc.id, doc.organization_id)
    storage_service.delete_document_object(
        getattr(doc, "storage_provider", None),
        getattr(doc, "storage_key", None),
        doc.storage_path,
    )
    await db.execute(
        delete(KnowledgeChunkORM).where(
            KnowledgeChunkORM.document_id == doc.id,
            KnowledgeChunkORM.organization_id == doc.organization_id,
        )
    )
    await db.execute(
        delete(KnowledgeIngestionJobORM).where(
            KnowledgeIngestionJobORM.document_id == doc.id,
            KnowledgeIngestionJobORM.organization_id == doc.organization_id,
        )
    )
    await db.delete(doc)


def _fmt_doc(d: KnowledgeDocumentORM) -> dict:
    return {
        "id": d.id,
        "title": d.title,
        "content_type": d.content_type,
        "status": d.status,
        "checksum": d.checksum,
        "file_size_bytes": getattr(d, "file_size_bytes", None),
        "storage_provider": getattr(d, "storage_provider", "local"),
        "error_message": getattr(d, "error_message", None),
        "source_id": d.source_id,
        "organization_id": d.organization_id,
        "environment": getattr(d, "environment", None) or "production",
        "created_at": d.created_at,
        "updated_at": d.updated_at,
    }
