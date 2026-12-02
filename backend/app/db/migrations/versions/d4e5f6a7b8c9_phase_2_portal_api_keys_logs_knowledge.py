"""Phase 2 — Developer Portal: API key metadata, request logs, knowledge storage fields

Revision ID: d4e5f6a7b8c9
Revises: c3d4e5f6a7b8
Create Date: 2026-12-02 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "d4e5f6a7b8c9"
down_revision: Union[str, None] = "c3d4e5f6a7b8"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("api_keys", sa.Column("environment", sa.String(), nullable=False, server_default="production"))
    op.add_column("api_keys", sa.Column("description", sa.String(), nullable=True))
    op.add_column("api_keys", sa.Column("revoked_at", sa.DateTime(), nullable=True))

    op.add_column("knowledge_documents", sa.Column("storage_provider", sa.String(), nullable=False, server_default="local"))
    op.add_column("knowledge_documents", sa.Column("storage_key", sa.String(), nullable=True))
    op.add_column("knowledge_documents", sa.Column("file_size_bytes", sa.Integer(), nullable=True))
    op.add_column("knowledge_documents", sa.Column("error_message", sa.String(), nullable=True))

    bind = op.get_bind()
    inspector = sa.inspect(bind)
    job_cols = {c["name"] for c in inspector.get_columns("knowledge_ingestion_jobs")}
    if "chunks_created" not in job_cols:
        op.add_column("knowledge_ingestion_jobs", sa.Column("chunks_created", sa.Integer(), nullable=True))
    if "started_at" not in job_cols:
        op.add_column("knowledge_ingestion_jobs", sa.Column("started_at", sa.DateTime(), nullable=True))
    if "completed_at" not in job_cols:
        op.add_column("knowledge_ingestion_jobs", sa.Column("completed_at", sa.DateTime(), nullable=True))

    op.create_table(
        "api_request_logs",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("organization_id", sa.String(), nullable=False),
        sa.Column("api_key_id", sa.String(), nullable=True),
        sa.Column("request_id", sa.String(length=32), nullable=False),
        sa.Column("method", sa.String(length=12), nullable=False),
        sa.Column("path", sa.String(), nullable=False),
        sa.Column("status_code", sa.Integer(), nullable=False),
        sa.Column("latency_ms", sa.Integer(), nullable=False),
        sa.Column("error_code", sa.String(), nullable=True),
        sa.Column("environment", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"]),
        sa.ForeignKeyConstraint(["api_key_id"], ["api_keys.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_api_request_logs_org_created", "api_request_logs", ["organization_id", "created_at"])
    op.create_index("ix_api_request_logs_api_key_id", "api_request_logs", ["api_key_id"])
    op.create_index("ix_api_request_logs_request_id", "api_request_logs", ["request_id"])


def downgrade() -> None:
    op.drop_index("ix_api_request_logs_request_id", table_name="api_request_logs")
    op.drop_index("ix_api_request_logs_api_key_id", table_name="api_request_logs")
    op.drop_index("ix_api_request_logs_org_created", table_name="api_request_logs")
    op.drop_table("api_request_logs")

    op.drop_column("knowledge_documents", "error_message")
    op.drop_column("knowledge_documents", "file_size_bytes")
    op.drop_column("knowledge_documents", "storage_key")
    op.drop_column("knowledge_documents", "storage_provider")

    op.drop_column("api_keys", "revoked_at")
    op.drop_column("api_keys", "description")
    op.drop_column("api_keys", "environment")
