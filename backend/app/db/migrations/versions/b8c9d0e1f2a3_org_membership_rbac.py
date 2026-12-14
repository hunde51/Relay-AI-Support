"""organizations / memberships / RBAC rules

Revision ID: b8c9d0e1f2a3
Revises: a6b7c8d9e0f1
Create Date: 2026-12-14 14:00:00.000000

1. Company roles collapse to exactly three: admin / developer / viewer.
   Existing rows are mapped (never deleted): manager -> admin,
   agent -> developer, anything unknown -> viewer (least privilege).
   CHECK constraints keep the set closed from now on.
2. invitations: the full UNIQUE (organization_id, email) made it impossible to
   reissue an invitation after it expired or was revoked. It is replaced by a
   PARTIAL unique index that only covers status = 'pending'. Existing rows are
   normalized (lower/trim email), stale pendings are marked 'expired', and any
   duplicate pendings keep the newest one and mark the rest 'revoked'.
3. users.removed_at — soft removal (history keeps its FK targets).
4. organizations.closure_requested_* — closure *requests* only.

Not reversible on downgrade: the role mapping and the invitation status /
email clean-up (the original values are not recorded; the data stays valid).
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "b8c9d0e1f2a3"
down_revision: Union[str, None] = "a6b7c8d9e0f1"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

ROLES_SQL = "('admin', 'developer', 'viewer')"


def upgrade() -> None:
    # ── 1. Roles ───────────────────────────────────────────────────────────
    for table in ("users", "invitations"):
        op.execute(f"UPDATE {table} SET role = 'admin' WHERE role = 'manager'")
        op.execute(f"UPDATE {table} SET role = 'developer' WHERE role = 'agent'")
        op.execute(f"UPDATE {table} SET role = 'viewer' WHERE role NOT IN {ROLES_SQL}")
        op.alter_column(table, "role", server_default="viewer")
        op.create_check_constraint(f"ck_{table}_role", table, f"role IN {ROLES_SQL}")

    # ── 2. Invitations: one *pending* invitation per (org, email) ─────────
    op.drop_constraint("uq_invitations_org_email", "invitations", type_="unique")
    op.execute("UPDATE invitations SET email = lower(trim(email)) WHERE email <> lower(trim(email))")
    op.execute(
        "UPDATE invitations SET status = 'expired' "
        "WHERE status = 'pending' AND expires_at < (now() AT TIME ZONE 'utc')"
    )
    op.execute(
        """
        UPDATE invitations SET status = 'revoked'
        WHERE id IN (
            SELECT id FROM (
                SELECT id, row_number() OVER (
                    PARTITION BY organization_id, email ORDER BY created_at DESC, id DESC
                ) AS rn
                FROM invitations WHERE status = 'pending'
            ) ranked WHERE rn > 1
        )
        """
    )
    op.create_index(
        "uq_invitations_org_email_pending",
        "invitations",
        ["organization_id", "email"],
        unique=True,
        postgresql_where=sa.text("status = 'pending'"),
    )

    # ── 3. Soft removal of members ────────────────────────────────────────
    op.add_column("users", sa.Column("removed_at", sa.DateTime(), nullable=True))

    # ── 4. Organization closure requests ──────────────────────────────────
    op.add_column("organizations", sa.Column("closure_requested_at", sa.DateTime(), nullable=True))
    op.add_column("organizations", sa.Column("closure_requested_by_user_id", sa.String(), nullable=True))
    op.add_column("organizations", sa.Column("closure_reason", sa.String(), nullable=True))


def downgrade() -> None:
    conn = op.get_bind()
    dupes = conn.execute(sa.text(
        "SELECT organization_id, email, count(*) FROM invitations "
        "GROUP BY organization_id, email HAVING count(*) > 1"
    )).fetchall()
    if dupes:
        raise RuntimeError(
            "Downgrade aborted: invitation history contains repeated (organization_id, email) "
            f"pairs ({len(dupes)} groups), which the old full UNIQUE constraint cannot hold. "
            "Archive or delete the historical (non-pending) duplicates manually first. "
            "No records were modified."
        )

    op.drop_column("organizations", "closure_reason")
    op.drop_column("organizations", "closure_requested_by_user_id")
    op.drop_column("organizations", "closure_requested_at")
    op.drop_column("users", "removed_at")

    op.drop_index("uq_invitations_org_email_pending", table_name="invitations")
    op.create_unique_constraint("uq_invitations_org_email", "invitations", ["organization_id", "email"])

    for table in ("users", "invitations"):
        op.drop_constraint(f"ck_{table}_role", table, type_="check")
        op.alter_column(table, "role", server_default="agent")
