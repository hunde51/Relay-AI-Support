"""Idempotency-Key for customer messages sent through the API

Revision ID: a8d3f1c6e2b9
Revises: f6b1d4e8a2c7
Create Date: 2026-12-25 16:00:00.000000

``POST /v1/tickets/{id}/messages`` accepts an ``Idempotency-Key``: a retried request returns the
message it already added instead of adding it twice. Records are kept 24 h (purged by the
knowledge maintenance beat, like ``ticket_idempotency_keys``).
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "a8d3f1c6e2b9"
down_revision: Union[str, None] = "f6b1d4e8a2c7"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "ticket_message_idempotency_keys",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("organization_id", sa.String(), sa.ForeignKey("organizations.id"), nullable=False),
        sa.Column("environment", sa.String(), nullable=False),
        sa.Column("key", sa.String(255), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("ticket_id", sa.String(), sa.ForeignKey("tickets.id", ondelete="CASCADE"), nullable=False),
        sa.Column("message_id", sa.String(), sa.ForeignKey("ticket_messages.id", ondelete="CASCADE"), nullable=False),
        sa.Column("api_key_id", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("organization_id", "environment", "key",
                            name="uq_ticket_message_idempotency_keys_scope_key"),
    )
    op.create_index("ix_ticket_message_idempotency_keys_created_at", "ticket_message_idempotency_keys", ["created_at"])


def downgrade() -> None:
    op.drop_index("ix_ticket_message_idempotency_keys_created_at", table_name="ticket_message_idempotency_keys")
    op.drop_table("ticket_message_idempotency_keys")
