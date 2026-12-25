"""Refresh sessions remember when the sign-in started (absolute lifetime)

Revision ID: f6b1d4e8a2c7
Revises: e5a9c3d7b1f6
Create Date: 2026-12-25 10:00:00.000000

Each refresh rotates the session row, so ``created_at`` only says when the
latest token was issued. ``signed_in_at`` is copied along the rotation chain,
and a session that reaches SESSION_MAX_LIFETIME_DAYS must sign in again.
Existing rows are backfilled with their own ``created_at`` (the oldest moment
that is known for them).
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "f6b1d4e8a2c7"
down_revision: Union[str, None] = "e5a9c3d7b1f6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("refresh_sessions", sa.Column("signed_in_at", sa.DateTime(), nullable=True))
    op.execute("UPDATE refresh_sessions SET signed_in_at = created_at WHERE signed_in_at IS NULL")


def downgrade() -> None:
    op.drop_column("refresh_sessions", "signed_in_at")
