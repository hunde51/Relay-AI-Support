"""AI answers from the knowledge base by default (owner decision 2026-12-25)

New companies: automatic execution on, confidence threshold 0.70 (column defaults; the JSON policy
defaults — customer replies allowed, widget + API channels — live in ``core.ai_policy``).

Existing companies that never saved their AI settings (no ``ai_settings_update`` audit entry and no
stored ``ai_policy``) get the same: they never chose. Companies that changed their AI settings keep
their choice.

Revision ID: b4e7c2a9d1f3
Revises: a8d3f1c6e2b9
"""
from alembic import op
import sqlalchemy as sa

revision = "b4e7c2a9d1f3"
down_revision = "a8d3f1c6e2b9"
branch_labels = None
depends_on = None

_UNTOUCHED = """
    organization_id NOT IN (SELECT organization_id FROM audit_logs
                            WHERE action = 'ai_settings_update' AND organization_id IS NOT NULL)
    AND (settings IS NULL OR NOT (settings::jsonb ? 'ai_policy'))
"""


def upgrade() -> None:
    op.alter_column("organization_settings", "auto_resolve_enabled", server_default=sa.true())
    op.alter_column("organization_settings", "human_approval_threshold", server_default="0.70")
    op.execute(f"""
        UPDATE organization_settings SET auto_resolve_enabled = true, human_approval_threshold = '0.70'
        WHERE auto_resolve_enabled = false AND human_approval_threshold = '0.85' AND {_UNTOUCHED}
    """)


def downgrade() -> None:
    op.alter_column("organization_settings", "auto_resolve_enabled", server_default=sa.false())
    op.alter_column("organization_settings", "human_approval_threshold", server_default="0.85")
    op.execute(f"""
        UPDATE organization_settings SET auto_resolve_enabled = false, human_approval_threshold = '0.85'
        WHERE auto_resolve_enabled = true AND human_approval_threshold = '0.70' AND {_UNTOUCHED}
    """)
