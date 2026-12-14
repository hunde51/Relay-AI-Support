"""auth_user_email_global_unique_and_token_version

Revision ID: a6b7c8d9e0f1
Revises: e5f6a7b8c9d0
Create Date: 2026-12-07 11:50:00.000000

Authentication hardening:
1. users.email — GLOBAL uniqueness (login resolves email -> single user).
   The migration ABORTS with a diagnostic if duplicates exist; it never
   deletes or merges user records.
2. users.token_version — JWT security-version counter for invalidation.
3. refresh_sessions — hashed, rotating refresh tokens with revocation.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = 'a6b7c8d9e0f1'
down_revision: Union[str, None] = 'e5f6a7b8c9d0'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _find_duplicate_emails() -> list[tuple[str, str]]:
    """Return (email, count) for globally duplicated user emails."""
    conn = op.get_bind()
    rows = conn.execute(sa.text(
        """
        SELECT lower(trim(email)) AS norm_email, count(*) AS c
        FROM users
        GROUP BY lower(trim(email))
        HAVING count(*) > 1
        """
    )).fetchall()
    return [(r[0], r[1]) for r in rows]


def upgrade() -> None:
    # ── 1. Abort on duplicates (never auto-merge, never delete) ────────────
    # Checked BEFORE normalizing: normalizing first would turn case-variant
    # duplicates inside one organization into a raw IntegrityError on
    # uq_users_organization_email instead of this diagnostic.
    duplicates = _find_duplicate_emails()
    if duplicates:
        lines = "\n".join(f"  - {email}: {count} accounts" for email, count in duplicates)
        raise RuntimeError(
            "Migration aborted: duplicate user emails exist across organizations.\n"
            "Global email uniqueness cannot be applied without resolving them.\n"
            f"{lines}\n"
            "The check is case/whitespace-insensitive and includes INACTIVE accounts,\n"
            "so deactivating a duplicate alone does not resolve it.\n"
            "Resolution options (manual, by an operator), per duplicate group:\n"
            "  1. Keep one account; give each obsolete duplicate a unique placeholder\n"
            "     email and deactivate it, e.g.\n"
            "     UPDATE users SET email = 'retired+' || id || '@invalid.local',\n"
            "                      is_active = false WHERE id IN (...); or\n"
            "  2. Delete obsolete duplicates that own no data (an operator decision).\n"
            "Then re-run the migration. No records were modified by this migration."
        )

    # ── 2. Normalize existing emails in place (trim + lowercase) ───────────
    # Safe now: no two rows collapse to the same normalized value.
    op.execute("UPDATE users SET email = lower(trim(email)) WHERE email <> lower(trim(email))")

    # ── 3. Global unique index on email ────────────────────────────────────
    op.create_index(
        'ix_users_email_unique',
        'users', ['email'],
        unique=True,
    )

    # ── 4. Token version for JWT invalidation ─────────────────────────────
    op.add_column(
        'users',
        sa.Column('token_version', sa.Integer(), nullable=False, server_default='0'),
    )

    # ── 5. Refresh sessions ───────────────────────────────────────────────
    op.create_table(
        'refresh_sessions',
        sa.Column('id', sa.String(), nullable=False),
        sa.Column('user_id', sa.String(), nullable=False),
        sa.Column('organization_id', sa.String(), nullable=False),
        sa.Column('token_hash', sa.String(), nullable=False),
        sa.Column('status', sa.String(), nullable=False, server_default='active'),
        sa.Column('expires_at', sa.DateTime(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.Column('revoked_at', sa.DateTime(), nullable=True),
        sa.Column('rotated_from', sa.String(), nullable=True),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['organization_id'], ['organizations.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_refresh_sessions_token_hash', 'refresh_sessions', ['token_hash'], unique=True)
    op.create_index('ix_refresh_sessions_user_id', 'refresh_sessions', ['user_id'])
    op.create_index('ix_refresh_sessions_organization_id', 'refresh_sessions', ['organization_id'])


def downgrade() -> None:
    # Email normalization (lower/trim) is intentionally not reversed: the
    # original casing is not recorded and normalized values remain valid.
    op.drop_index('ix_refresh_sessions_organization_id', table_name='refresh_sessions')
    op.drop_index('ix_refresh_sessions_user_id', table_name='refresh_sessions')
    op.drop_index('ix_refresh_sessions_token_hash', table_name='refresh_sessions')
    op.drop_table('refresh_sessions')
    op.drop_column('users', 'token_version')
    op.drop_index('ix_users_email_unique', table_name='users')
