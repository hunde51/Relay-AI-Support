"""tenant_isolation_constraints

Revision ID: e5f6a7b8c9d0
Revises: 341393ab628f
Create Date: 2026-12-05 20:55:00.000000

Security/multi-tenancy hardening:
- tickets.organization_id, ai_runs.organization_id: NULLable -> NOT NULL
- knowledge_sources: UNIQUE (organization_id, name) — kills the
  concurrent "Uploads" default-source race
- knowledge_documents: UNIQUE (organization_id, checksum) — upload-time
  dedup guarantee at the DB level
- api_request_logs.request_id: UNIQUE — correlation id must be unique
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = 'e5f6a7b8c9d0'
down_revision: Union[str, None] = '341393ab628f'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # ── NOT NULL on tenant columns ─────────────────────────────────────────
    # Reassign orphans before tightening. Tickets without an org cannot be
    # attributed; drop them (dev data) rather than blocking the migration.
    op.execute("DELETE FROM tickets WHERE organization_id IS NULL")
    op.execute("DELETE FROM ai_runs WHERE organization_id IS NULL")
    op.alter_column('tickets', 'organization_id', existing_type=sa.String(), nullable=False)
    op.alter_column('ai_runs', 'organization_id', existing_type=sa.String(), nullable=False)

    # ── Unique constraints ──────────────────────────────────────────────────
    # Remove duplicates first (keep the earliest row per (org, name))
    op.execute(
        """
        DELETE FROM knowledge_sources
        WHERE id NOT IN (
            SELECT MIN(id) FROM knowledge_sources
            GROUP BY organization_id, name
        )
        """
    )
    op.create_unique_constraint(
        'uq_knowledge_sources_org_name', 'knowledge_sources',
        ['organization_id', 'name'],
    )

    # Documents: keep the earliest per (org, checksum); drop later duplicates
    op.execute(
        """
        DELETE FROM knowledge_documents
        WHERE id NOT IN (
            SELECT MIN(id) FROM knowledge_documents
            GROUP BY organization_id, checksum
        )
        """
    )
    op.create_unique_constraint(
        'uq_knowledge_documents_org_checksum', 'knowledge_documents',
        ['organization_id', 'checksum'],
    )

    op.execute(
        """
        DELETE FROM api_request_logs
        WHERE request_id IS NOT NULL AND request_id NOT IN (
            SELECT MIN(id) FROM api_request_logs
            WHERE request_id IS NOT NULL
            GROUP BY request_id
        )
        """
    )
    op.create_unique_constraint(
        'uq_api_request_logs_request_id', 'api_request_logs',
        ['request_id'],
    )


def downgrade() -> None:
    op.drop_constraint('uq_api_request_logs_request_id', 'api_request_logs', type_='unique')
    op.drop_constraint('uq_knowledge_documents_org_checksum', 'knowledge_documents', type_='unique')
    op.drop_constraint('uq_knowledge_sources_org_name', 'knowledge_sources', type_='unique')
    op.alter_column('ai_runs', 'organization_id', existing_type=sa.String(), nullable=True)
    op.alter_column('tickets', 'organization_id', existing_type=sa.String(), nullable=True)
