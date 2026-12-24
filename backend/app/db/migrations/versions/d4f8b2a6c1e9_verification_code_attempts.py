"""Email verification by 6-digit code: email_verification_tokens.attempts

Revision ID: d4f8b2a6c1e9
Revises: c3e7a1f9d2b4
Create Date: 2026-12-24 14:00:00.000000

Verification switched from a long emailed link to a short code typed into the
app. Wrong entries are counted per code (5 burn it). Rows issued as links
before this revision are closed: they can never match a code.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "d4f8b2a6c1e9"
down_revision: Union[str, None] = "c3e7a1f9d2b4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("email_verification_tokens",
                  sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"))
    op.execute("UPDATE email_verification_tokens SET used_at = CURRENT_TIMESTAMP WHERE used_at IS NULL")


def downgrade() -> None:
    op.drop_column("email_verification_tokens", "attempts")
