"""Pending signups: no user or organization until the email code is entered

Revision ID: e5a9c3d7b1f6
Revises: d4f8b2a6c1e9
Create Date: 2026-12-24 16:00:00.000000

Self-signup (when email verification is required) now stores the request in
``pending_signups`` and creates the organization, admin user and session only
after the emailed 6-digit code is confirmed. Rows hold hashes only and are
deleted on completion or after they expire.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "e5a9c3d7b1f6"
down_revision: Union[str, None] = "d4f8b2a6c1e9"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "pending_signups",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("email", sa.String(), nullable=False, unique=True),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("org_name", sa.String(), nullable=False),
        sa.Column("password_hash", sa.String(), nullable=False),
        sa.Column("signup_token_hash", sa.String(length=64), nullable=False, unique=True),
        sa.Column("code_hash", sa.String(length=64), nullable=False),
        sa.Column("code_expires_at", sa.DateTime(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_pending_signups_expires_at", "pending_signups", ["expires_at"])


def downgrade() -> None:
    op.drop_index("ix_pending_signups_expires_at", table_name="pending_signups")
    op.drop_table("pending_signups")
