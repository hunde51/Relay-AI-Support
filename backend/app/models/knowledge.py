from datetime import UTC, datetime

from sqlalchemy import (
    CheckConstraint, DateTime, ForeignKey, Index, Integer, JSON, String, UniqueConstraint, text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin, make_id, utc_now


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


_SOURCE_TYPES = ("file_upload", "website", "api")
_DOC_STATUSES = ("pending", "processing", "ingested", "empty_content", "failed", "deleting", "deleted")
_VERSION_STATUSES = (
    "pending", "processing", "ingested", "empty_content", "failed", "canceled", "superseded", "deleted",
)
_JOB_STATUSES = ("queued", "processing", "completed", "failed", "canceled")


class KnowledgeSourceORM(TimestampMixin, Base):
    __tablename__ = "knowledge_sources"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: make_id("SRC"))
    organization_id: Mapped[str] = mapped_column(ForeignKey("organizations.id"), nullable=False)
    name: Mapped[str] = mapped_column(String, nullable=False)
    # Controlled values (doc 13): only ``file_upload`` is enabled.
    source_type: Mapped[str] = mapped_column(String, nullable=False, default="file_upload")
    # ``active`` or ``deleted`` (soft delete keeps deleted documents' rows valid).
    status: Mapped[str] = mapped_column(String, default="active", nullable=False)

    documents: Mapped[list["KnowledgeDocumentORM"]] = relationship(back_populates="source")

    __table_args__ = (
        Index("ix_knowledge_sources_organization_id", "organization_id"),
        # Names are unique among live sources only.
        Index(
            "ux_knowledge_sources_org_name_live", "organization_id", "name", unique=True,
            postgresql_where=text("status <> 'deleted'"), sqlite_where=text("status <> 'deleted'"),
        ),
        CheckConstraint(_in("source_type", _SOURCE_TYPES), name="ck_knowledge_sources_source_type"),
        CheckConstraint("status IN ('active', 'deleted')", name="ck_knowledge_sources_status"),
    )


class KnowledgeDocumentORM(TimestampMixin, Base):
    __tablename__ = "knowledge_documents"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: make_id("DOC"))
    organization_id: Mapped[str] = mapped_column(ForeignKey("organizations.id"), nullable=False)
    source_id: Mapped[str] = mapped_column(ForeignKey("knowledge_sources.id"), nullable=False)
    title: Mapped[str] = mapped_column(String, nullable=False)
    # File fields mirror the active (or, before first publication, the newest) version.
    content_type: Mapped[str] = mapped_column(String, nullable=False)
    storage_provider: Mapped[str] = mapped_column(String, default="local", nullable=False)
    storage_key: Mapped[str | None] = mapped_column(String, nullable=True)
    storage_path: Mapped[str | None] = mapped_column(String)
    file_size_bytes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Cleared when deletion starts so the same content can be uploaded again.
    checksum: Mapped[str | None] = mapped_column(String, index=True)
    status: Mapped[str] = mapped_column(String, default="pending", nullable=False)
    error_code: Mapped[str | None] = mapped_column(String, nullable=True)
    # Customer-safe message only (never raw exception text).
    error_message: Mapped[str | None] = mapped_column(String, nullable=True)
    # Data environment (doc 12): test API keys only search test documents.
    environment: Mapped[str] = mapped_column(String, default="production", server_default="production", nullable=False)
    # The searchable version (doc 13). NULL: nothing searchable yet.
    active_version_id: Mapped[str | None] = mapped_column(
        ForeignKey("knowledge_document_versions.id", use_alter=True, name="fk_knowledge_documents_active_version"),
        nullable=True,
    )
    deletion_requested_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    cleanup_attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    cleanup_error_code: Mapped[str | None] = mapped_column(String, nullable=True)
    next_cleanup_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    source: Mapped["KnowledgeSourceORM"] = relationship(back_populates="documents")
    chunks: Mapped[list["KnowledgeChunkORM"]] = relationship(back_populates="document")

    __table_args__ = (
        Index("ix_knowledge_documents_organization_id", "organization_id"),
        UniqueConstraint("organization_id", "environment", "checksum", name="uq_knowledge_documents_org_env_checksum"),
        CheckConstraint("environment IN ('test', 'production')", name="ck_knowledge_documents_environment"),
        CheckConstraint(_in("status", _DOC_STATUSES), name="ck_knowledge_documents_status"),
        Index("ix_knowledge_documents_status", "status"),
    )


class KnowledgeDocumentVersionORM(TimestampMixin, Base):
    """One uploaded file of a document. Only ``document.active_version_id`` is searchable."""

    __tablename__ = "knowledge_document_versions"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: make_id("KDV"))
    organization_id: Mapped[str] = mapped_column(ForeignKey("organizations.id"), nullable=False)
    document_id: Mapped[str] = mapped_column(ForeignKey("knowledge_documents.id"), nullable=False)
    version_number: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String, default="pending", nullable=False)
    original_filename: Mapped[str | None] = mapped_column(String, nullable=True)
    content_type: Mapped[str] = mapped_column(String, nullable=False)
    storage_provider: Mapped[str] = mapped_column(String, default="local", nullable=False)
    storage_key: Mapped[str | None] = mapped_column(String, nullable=True)
    storage_path: Mapped[str | None] = mapped_column(String, nullable=True)
    file_size_bytes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    checksum: Mapped[str | None] = mapped_column(String, nullable=True)
    error_code: Mapped[str | None] = mapped_column(String, nullable=True)
    error_message: Mapped[str | None] = mapped_column(String, nullable=True)
    chunk_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # The ingestion job whose chunks/vectors are this version's live index.
    indexed_job_id: Mapped[str | None] = mapped_column(String, nullable=True)
    created_by_user_id: Mapped[str | None] = mapped_column(String, nullable=True)
    published_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    superseded_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # Original file kept for recovery until this time (30 days after replacement).
    retain_until: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    file_deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    __table_args__ = (
        UniqueConstraint("document_id", "version_number", name="uq_knowledge_document_versions_number"),
        Index("ix_knowledge_document_versions_document_id", "document_id"),
        Index("ix_knowledge_document_versions_organization_id", "organization_id"),
        CheckConstraint(_in("status", _VERSION_STATUSES), name="ck_knowledge_document_versions_status"),
    )


class KnowledgeChunkORM(Base):
    __tablename__ = "knowledge_chunks"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: make_id("CHK"))
    organization_id: Mapped[str] = mapped_column(ForeignKey("organizations.id"), nullable=False)
    document_id: Mapped[str] = mapped_column(ForeignKey("knowledge_documents.id"), nullable=False)
    version_id: Mapped[str] = mapped_column(ForeignKey("knowledge_document_versions.id"), nullable=False)
    # Index build (ingestion job id, or ``legacy``) that produced this chunk.
    index_id: Mapped[str] = mapped_column(String, nullable=False)
    chunk_index: Mapped[str] = mapped_column(String, nullable=False)
    content: Mapped[str] = mapped_column(String, nullable=False)
    content_hash: Mapped[str] = mapped_column(String, nullable=False)
    token_count: Mapped[str | None] = mapped_column(String)
    embedding_id: Mapped[str | None] = mapped_column(String)
    metadata_json: Mapped[dict | None] = mapped_column("metadata", JSON)
    created_at: Mapped[datetime] = mapped_column(String, nullable=False, default=lambda: datetime.now(UTC).replace(tzinfo=None).isoformat())

    document: Mapped["KnowledgeDocumentORM"] = relationship(back_populates="chunks")

    __table_args__ = (
        UniqueConstraint("index_id", "chunk_index", name="uq_knowledge_chunks_index_chunk"),
        Index("ix_knowledge_chunks_organization_id", "organization_id"),
        Index("ix_knowledge_chunks_document_id", "document_id"),
        Index("ix_knowledge_chunks_index_id", "index_id"),
    )


class KnowledgeIngestionJobORM(TimestampMixin, Base):
    __tablename__ = "knowledge_ingestion_jobs"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: make_id("ING"))
    organization_id: Mapped[str] = mapped_column(ForeignKey("organizations.id"), nullable=False)
    document_id: Mapped[str] = mapped_column(ForeignKey("knowledge_documents.id"), nullable=False)
    version_id: Mapped[str] = mapped_column(ForeignKey("knowledge_document_versions.id"), nullable=False)
    kind: Mapped[str] = mapped_column(String, default="ingest", server_default="ingest", nullable=False)
    status: Mapped[str] = mapped_column(String, default="queued", nullable=False)
    chunks_created: Mapped[int | None] = mapped_column(Integer)
    error_code: Mapped[str | None] = mapped_column(String, nullable=True)
    # Customer-safe message only.
    error: Mapped[str | None] = mapped_column(String)
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    auto_retries: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    next_retry_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    cancel_requested_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    requested_by_user_id: Mapped[str | None] = mapped_column(String, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime)
    # Set once this build's vectors/chunks are removed (stale or failed builds).
    index_purged_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    metadata_json: Mapped[dict | None] = mapped_column("metadata", JSON)
    # Doc 21: how this build's vectors and chunks were made. NULL = built before doc 21 (stale).
    embedding_signature: Mapped[str | None] = mapped_column(String, nullable=True)
    embedding_config: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    chunking_signature: Mapped[str | None] = mapped_column(String, nullable=True)
    chunking_config: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    __table_args__ = (
        Index("ix_knowledge_ingestion_jobs_document_id", "document_id"),
        Index("ix_knowledge_ingestion_jobs_embedding_signature", "embedding_signature"),
        Index("ix_knowledge_ingestion_jobs_status", "status"),
        # One queued-or-processing job per document version (doc 13).
        Index(
            "ux_knowledge_ingestion_jobs_active_version", "version_id", unique=True,
            postgresql_where=text("status IN ('queued', 'processing')"),
            sqlite_where=text("status IN ('queued', 'processing')"),
        ),
        CheckConstraint(_in("status", _JOB_STATUSES), name="ck_knowledge_ingestion_jobs_status"),
        CheckConstraint("kind IN ('ingest', 'reindex')", name="ck_knowledge_ingestion_jobs_kind"),
    )
