"""Knowledge documents: versions, index builds, job control, soft deletion

Revision ID: d1e2f3a4b5c6
Revises: c9d0e1f2a3b4
Create Date: 2026-12-14 21:00:00.000000

Doc 13. Nothing is deleted from existing data.

1. ``knowledge_document_versions`` (new). Every existing document gets
   version 1 carrying its file, checksum and status. A document that was
   ``ingested`` but has no chunks (the old pipeline marked empty documents
   ingested) becomes ``pending`` so it is processed again.
2. ``knowledge_documents``: ``active_version_id`` (version 1 of ingested
   documents), ``error_code``, deletion/cleanup columns, status CHECK.
   Old statuses map: queued/ingesting/running → processing; unknown → failed.
   Stored raw error text is replaced by the generic safe message.
3. ``knowledge_chunks``: ``version_id`` and ``index_id``. Existing chunks
   belong to version 1 under the legacy index ``legacy:<version_id>`` (their
   Qdrant points have no ``index_id`` and are matched by document id).
   Uniqueness moves from (document, chunk_index) to (index, chunk_index).
4. ``knowledge_ingestion_jobs``: ``version_id``, ``kind`` and retry/cancel
   columns; running → processing; at most one queued/processing job per
   version (older duplicates are canceled); partial unique index.
5. ``knowledge_sources``: controlled ``source_type`` (every existing value
   becomes ``file_upload``, the only working type), status CHECK, and name
   uniqueness among non-deleted sources only.

Downgrade refuses (changing nothing) once data exists that the old schema
cannot represent: several versions of a document, soft-deleted documents or
sources, or two index builds of one document.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "d1e2f3a4b5c6"
down_revision: Union[str, None] = "c9d0e1f2a3b4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

NOW_UTC = "(now() AT TIME ZONE 'utc')"
DOC_STATUSES = "('pending', 'processing', 'ingested', 'empty_content', 'failed', 'deleting', 'deleted')"
VERSION_STATUSES = "('pending', 'processing', 'ingested', 'empty_content', 'failed', 'canceled', 'superseded', 'deleted')"
JOB_STATUSES = "('queued', 'processing', 'completed', 'failed', 'canceled')"
UNEXPECTED = "Something went wrong while processing this document."


def upgrade() -> None:
    # ── documents: new columns + status normalisation ────────────────────────
    op.add_column("knowledge_documents", sa.Column("error_code", sa.String(), nullable=True))
    op.add_column("knowledge_documents", sa.Column("active_version_id", sa.String(), nullable=True))
    op.add_column("knowledge_documents", sa.Column("deletion_requested_at", sa.DateTime(), nullable=True))
    op.add_column("knowledge_documents", sa.Column("deleted_at", sa.DateTime(), nullable=True))
    op.add_column("knowledge_documents", sa.Column("cleanup_attempts", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("knowledge_documents", sa.Column("cleanup_error_code", sa.String(), nullable=True))
    op.add_column("knowledge_documents", sa.Column("next_cleanup_at", sa.DateTime(), nullable=True))

    op.execute("UPDATE knowledge_documents SET status = 'processing' WHERE status IN ('queued', 'ingesting', 'running')")
    op.execute(f"UPDATE knowledge_documents SET status = 'failed' WHERE status NOT IN {DOC_STATUSES}")
    op.execute(
        "UPDATE knowledge_documents d SET status = 'pending', error_message = NULL "
        "WHERE d.status = 'ingested' AND NOT EXISTS "
        "(SELECT 1 FROM knowledge_chunks c WHERE c.document_id = d.id)"
    )
    op.execute(
        f"UPDATE knowledge_documents SET error_code = 'unexpected_error', error_message = '{UNEXPECTED}' "
        "WHERE status = 'failed'"
    )
    op.execute("UPDATE knowledge_documents SET error_message = NULL WHERE status <> 'failed'")

    # ── versions table + version 1 for every document ────────────────────────
    op.create_table(
        "knowledge_document_versions",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("organization_id", sa.String(), sa.ForeignKey("organizations.id"), nullable=False),
        sa.Column("document_id", sa.String(), sa.ForeignKey("knowledge_documents.id"), nullable=False),
        sa.Column("version_number", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(), nullable=False, server_default="pending"),
        sa.Column("original_filename", sa.String(), nullable=True),
        sa.Column("content_type", sa.String(), nullable=False),
        sa.Column("storage_provider", sa.String(), nullable=False, server_default="local"),
        sa.Column("storage_key", sa.String(), nullable=True),
        sa.Column("storage_path", sa.String(), nullable=True),
        sa.Column("file_size_bytes", sa.Integer(), nullable=True),
        sa.Column("checksum", sa.String(), nullable=True),
        sa.Column("error_code", sa.String(), nullable=True),
        sa.Column("error_message", sa.String(), nullable=True),
        sa.Column("chunk_count", sa.Integer(), nullable=True),
        sa.Column("indexed_job_id", sa.String(), nullable=True),
        sa.Column("created_by_user_id", sa.String(), nullable=True),
        sa.Column("published_at", sa.DateTime(), nullable=True),
        sa.Column("superseded_at", sa.DateTime(), nullable=True),
        sa.Column("retain_until", sa.DateTime(), nullable=True),
        sa.Column("file_deleted_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("document_id", "version_number", name="uq_knowledge_document_versions_number"),
        sa.CheckConstraint(f"status IN {VERSION_STATUSES}", name="ck_knowledge_document_versions_status"),
    )
    op.create_index("ix_knowledge_document_versions_document_id", "knowledge_document_versions", ["document_id"])
    op.create_index("ix_knowledge_document_versions_organization_id", "knowledge_document_versions", ["organization_id"])

    op.execute(
        "INSERT INTO knowledge_document_versions (id, organization_id, document_id, version_number, status, "
        "original_filename, content_type, storage_provider, storage_key, storage_path, file_size_bytes, checksum, "
        "error_code, error_message, chunk_count, published_at, created_at, updated_at) "
        "SELECT 'KDV-' || upper(substr(md5('kdv:' || d.id), 1, 12)), d.organization_id, d.id, 1, "
        "CASE WHEN d.status IN ('deleting', 'deleted') THEN 'deleted' ELSE d.status END, "
        "d.title, d.content_type, d.storage_provider, d.storage_key, d.storage_path, d.file_size_bytes, d.checksum, "
        "d.error_code, d.error_message, "
        "(SELECT count(*) FROM knowledge_chunks c WHERE c.document_id = d.id), "
        "CASE WHEN d.status = 'ingested' THEN d.updated_at END, d.created_at, d.updated_at "
        "FROM knowledge_documents d"
    )
    # Chunks written before index builds form the legacy build of version 1.
    op.execute(
        "UPDATE knowledge_document_versions v SET indexed_job_id = 'legacy:' || v.id "
        "WHERE EXISTS (SELECT 1 FROM knowledge_chunks c WHERE c.document_id = v.document_id)"
    )
    op.execute(
        "UPDATE knowledge_documents d SET active_version_id = v.id FROM knowledge_document_versions v "
        "WHERE v.document_id = d.id AND d.status = 'ingested'"
    )
    op.create_foreign_key(
        "fk_knowledge_documents_active_version", "knowledge_documents", "knowledge_document_versions",
        ["active_version_id"], ["id"],
    )
    op.create_check_constraint("ck_knowledge_documents_status", "knowledge_documents", f"status IN {DOC_STATUSES}")
    op.create_index("ix_knowledge_documents_status", "knowledge_documents", ["status"])

    # ── chunks ───────────────────────────────────────────────────────────────
    op.add_column("knowledge_chunks", sa.Column("version_id", sa.String(), nullable=True))
    op.add_column("knowledge_chunks", sa.Column("index_id", sa.String(), nullable=True))
    op.execute(
        "UPDATE knowledge_chunks c SET version_id = v.id, index_id = 'legacy:' || v.id "
        "FROM knowledge_document_versions v WHERE v.document_id = c.document_id AND v.version_number = 1"
    )
    op.alter_column("knowledge_chunks", "version_id", nullable=False)
    op.alter_column("knowledge_chunks", "index_id", nullable=False)
    op.create_foreign_key(
        "fk_knowledge_chunks_version_id", "knowledge_chunks", "knowledge_document_versions", ["version_id"], ["id"],
    )
    op.drop_constraint("uq_knowledge_chunks_document_index", "knowledge_chunks", type_="unique")
    op.create_unique_constraint("uq_knowledge_chunks_index_chunk", "knowledge_chunks", ["index_id", "chunk_index"])
    op.create_index("ix_knowledge_chunks_document_id", "knowledge_chunks", ["document_id"])
    op.create_index("ix_knowledge_chunks_index_id", "knowledge_chunks", ["index_id"])

    # ── ingestion jobs ───────────────────────────────────────────────────────
    op.add_column("knowledge_ingestion_jobs", sa.Column("version_id", sa.String(), nullable=True))
    op.add_column("knowledge_ingestion_jobs", sa.Column("kind", sa.String(), nullable=False, server_default="ingest"))
    op.add_column("knowledge_ingestion_jobs", sa.Column("error_code", sa.String(), nullable=True))
    op.add_column("knowledge_ingestion_jobs", sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("knowledge_ingestion_jobs", sa.Column("auto_retries", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("knowledge_ingestion_jobs", sa.Column("next_retry_at", sa.DateTime(), nullable=True))
    op.add_column("knowledge_ingestion_jobs", sa.Column("cancel_requested_at", sa.DateTime(), nullable=True))
    op.add_column("knowledge_ingestion_jobs", sa.Column("requested_by_user_id", sa.String(), nullable=True))
    op.add_column("knowledge_ingestion_jobs", sa.Column("index_purged_at", sa.DateTime(), nullable=True))
    op.execute(
        "UPDATE knowledge_ingestion_jobs j SET version_id = v.id "
        "FROM knowledge_document_versions v WHERE v.document_id = j.document_id AND v.version_number = 1"
    )
    op.execute("UPDATE knowledge_ingestion_jobs SET status = 'processing' WHERE status = 'running'")
    op.execute(f"UPDATE knowledge_ingestion_jobs SET status = 'failed' WHERE status NOT IN {JOB_STATUSES}")
    op.execute(
        f"UPDATE knowledge_ingestion_jobs SET error_code = 'unexpected_error', error = '{UNEXPECTED}' "
        "WHERE status = 'failed'"
    )
    op.execute("UPDATE knowledge_ingestion_jobs SET error = NULL WHERE status <> 'failed'")
    # Old builds are tracked by their legacy index id, not by job id.
    op.execute(f"UPDATE knowledge_ingestion_jobs SET index_purged_at = {NOW_UTC}")
    # Keep only the newest active job per version.
    op.execute(
        f"UPDATE knowledge_ingestion_jobs j SET status = 'canceled', completed_at = {NOW_UTC}, "
        "error_code = 'canceled', error = 'Processing was canceled.' "
        "WHERE j.status IN ('queued', 'processing') AND EXISTS ("
        "SELECT 1 FROM knowledge_ingestion_jobs k WHERE k.version_id = j.version_id "
        "AND k.status IN ('queued', 'processing') "
        "AND (k.created_at > j.created_at OR (k.created_at = j.created_at AND k.id > j.id)))"
    )
    op.alter_column("knowledge_ingestion_jobs", "version_id", nullable=False)
    op.create_foreign_key(
        "fk_knowledge_ingestion_jobs_version_id", "knowledge_ingestion_jobs", "knowledge_document_versions",
        ["version_id"], ["id"],
    )
    op.create_check_constraint("ck_knowledge_ingestion_jobs_status", "knowledge_ingestion_jobs", f"status IN {JOB_STATUSES}")
    op.create_check_constraint("ck_knowledge_ingestion_jobs_kind", "knowledge_ingestion_jobs", "kind IN ('ingest', 'reindex')")
    op.create_index("ix_knowledge_ingestion_jobs_document_id", "knowledge_ingestion_jobs", ["document_id"])
    op.create_index("ix_knowledge_ingestion_jobs_status", "knowledge_ingestion_jobs", ["status"])
    op.create_index(
        "ux_knowledge_ingestion_jobs_active_version", "knowledge_ingestion_jobs", ["version_id"], unique=True,
        postgresql_where=sa.text("status IN ('queued', 'processing')"),
    )

    # ── sources ──────────────────────────────────────────────────────────────
    op.execute("UPDATE knowledge_sources SET source_type = 'file_upload' WHERE source_type <> 'file_upload'")
    op.execute("UPDATE knowledge_sources SET status = 'active' WHERE status NOT IN ('active', 'deleted')")
    op.alter_column("knowledge_sources", "source_type", server_default="file_upload")
    op.create_check_constraint(
        "ck_knowledge_sources_source_type", "knowledge_sources", "source_type IN ('file_upload', 'website', 'api')",
    )
    op.create_check_constraint("ck_knowledge_sources_status", "knowledge_sources", "status IN ('active', 'deleted')")
    op.drop_constraint("uq_knowledge_sources_org_name", "knowledge_sources", type_="unique")
    op.create_index(
        "ux_knowledge_sources_org_name_live", "knowledge_sources", ["organization_id", "name"], unique=True,
        postgresql_where=sa.text("status <> 'deleted'"),
    )


def downgrade() -> None:
    conn = op.get_bind()
    blockers = {
        "documents with more than one version": (
            "SELECT count(*) FROM (SELECT document_id FROM knowledge_document_versions "
            "GROUP BY document_id HAVING count(*) > 1) x"
        ),
        "deleting or deleted documents": (
            "SELECT count(*) FROM knowledge_documents WHERE status IN ('deleting', 'deleted')"
        ),
        "deleted sources": "SELECT count(*) FROM knowledge_sources WHERE status = 'deleted'",
        "documents with several index builds": (
            "SELECT count(*) FROM (SELECT document_id, chunk_index FROM knowledge_chunks "
            "GROUP BY document_id, chunk_index HAVING count(*) > 1) x"
        ),
    }
    found = {name: conn.execute(sa.text(sql)).scalar() for name, sql in blockers.items()}
    found = {k: v for k, v in found.items() if v}
    if found:
        raise RuntimeError(
            "Downgrade aborted: the previous schema cannot represent "
            + ", ".join(f"{v} {k}" for k, v in found.items())
            + ". Nothing was changed."
        )

    op.drop_index("ux_knowledge_sources_org_name_live", table_name="knowledge_sources")
    op.create_unique_constraint("uq_knowledge_sources_org_name", "knowledge_sources", ["organization_id", "name"])
    op.drop_constraint("ck_knowledge_sources_status", "knowledge_sources", type_="check")
    op.drop_constraint("ck_knowledge_sources_source_type", "knowledge_sources", type_="check")
    op.alter_column("knowledge_sources", "source_type", server_default=None)

    op.drop_index("ux_knowledge_ingestion_jobs_active_version", table_name="knowledge_ingestion_jobs")
    op.drop_index("ix_knowledge_ingestion_jobs_status", table_name="knowledge_ingestion_jobs")
    op.drop_index("ix_knowledge_ingestion_jobs_document_id", table_name="knowledge_ingestion_jobs")
    op.drop_constraint("ck_knowledge_ingestion_jobs_kind", "knowledge_ingestion_jobs", type_="check")
    op.drop_constraint("ck_knowledge_ingestion_jobs_status", "knowledge_ingestion_jobs", type_="check")
    op.drop_constraint("fk_knowledge_ingestion_jobs_version_id", "knowledge_ingestion_jobs", type_="foreignkey")
    op.execute("UPDATE knowledge_ingestion_jobs SET status = 'running' WHERE status = 'processing'")
    op.execute("UPDATE knowledge_ingestion_jobs SET status = 'failed' WHERE status = 'canceled'")
    for col in ("index_purged_at", "requested_by_user_id", "cancel_requested_at", "next_retry_at",
                "auto_retries", "attempts", "error_code", "kind", "version_id"):
        op.drop_column("knowledge_ingestion_jobs", col)

    op.drop_index("ix_knowledge_chunks_index_id", table_name="knowledge_chunks")
    op.drop_index("ix_knowledge_chunks_document_id", table_name="knowledge_chunks")
    op.drop_constraint("uq_knowledge_chunks_index_chunk", "knowledge_chunks", type_="unique")
    op.create_unique_constraint("uq_knowledge_chunks_document_index", "knowledge_chunks", ["document_id", "chunk_index"])
    op.drop_constraint("fk_knowledge_chunks_version_id", "knowledge_chunks", type_="foreignkey")
    op.drop_column("knowledge_chunks", "index_id")
    op.drop_column("knowledge_chunks", "version_id")

    op.drop_index("ix_knowledge_documents_status", table_name="knowledge_documents")
    op.drop_constraint("ck_knowledge_documents_status", "knowledge_documents", type_="check")
    op.drop_constraint("fk_knowledge_documents_active_version", "knowledge_documents", type_="foreignkey")
    op.execute("UPDATE knowledge_documents SET status = 'ingesting' WHERE status = 'processing'")
    op.execute("UPDATE knowledge_documents SET status = 'failed' WHERE status = 'empty_content'")
    op.drop_index("ix_knowledge_document_versions_organization_id", table_name="knowledge_document_versions")
    op.drop_index("ix_knowledge_document_versions_document_id", table_name="knowledge_document_versions")
    op.drop_table("knowledge_document_versions")
    for col in ("next_cleanup_at", "cleanup_error_code", "cleanup_attempts", "deleted_at",
                "deletion_requested_at", "active_version_id", "error_code"):
        op.drop_column("knowledge_documents", col)
