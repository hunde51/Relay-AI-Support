"""Team management: organization owner, invitation delivery state, seats and company caps

Revision ID: b6c7d8e9f0a1
Revises: a5b6c7d8e9f0
Create Date: 2026-12-15 19:00:00.000000

Doc 18. No row is deleted and organizations.plan values are unchanged.

organizations
  - owner_user_id → users.id (ON DELETE RESTRICT). Backfill: the earliest-created active,
    non-removed admin of each organization. Organizations without one keep NULL (logged); the
    platform assigns an owner later (recover-admin, then POST /platform-admin/api/companies/
    {id}/owner).
invitations
  - email_status (pending_send | sent | failed | not_configured), email_last_sent_at,
    email_send_count, email_last_error_code, pending_token_hash, revoked_at,
    revoked_by_user_id, accepted_user_id, invited_as_owner.
  - Backfill: email_status 'sent', email_send_count 1, email_last_sent_at = created_at (the
    old code sent on creation; later resends weren't recorded), invited_as_owner false;
    revoked_at = updated_at for revoked rows; accepted_user_id = the user of the same
    organization with the invitation's email, when one exists.
  - CHECK on email_status; index (organization_id, status).
organization_settings
  - max_members (platform override of the plan's seats) and self_limits (company caps, JSON).

Downgrade drops everything above (owner, delivery state, caps and seat overrides are lost).
"""
import logging

import sqlalchemy as sa
from alembic import op

revision = "b6c7d8e9f0a1"
down_revision = "a5b6c7d8e9f0"
branch_labels = None
depends_on = None

log = logging.getLogger("alembic.runtime.migration")


def upgrade() -> None:
    bind = op.get_bind()

    # ── organizations.owner_user_id ──────────────────────────────────────────
    op.add_column("organizations", sa.Column("owner_user_id", sa.String(), nullable=True))
    op.create_foreign_key(
        "fk_organizations_owner_user_id", "organizations", "users",
        ["owner_user_id"], ["id"], ondelete="RESTRICT",
    )
    bind.execute(sa.text("""
        UPDATE organizations o SET owner_user_id = (
            SELECT u.id FROM users u
            WHERE u.organization_id = o.id AND u.role = 'admin'
              AND u.is_active = true AND u.removed_at IS NULL
            ORDER BY u.created_at ASC, u.id ASC
            LIMIT 1
        )
        WHERE o.owner_user_id IS NULL
    """))
    owned = bind.execute(sa.text("SELECT count(*) FROM organizations WHERE owner_user_id IS NOT NULL")).scalar()
    orphan = bind.execute(sa.text("SELECT count(*) FROM organizations WHERE owner_user_id IS NULL")).scalar()
    log.info("doc 18: owners backfilled=%s organizations_without_active_admin=%s", owned, orphan)

    # ── invitations: delivery and lifecycle columns ──────────────────────────
    # Server defaults fill existing rows ('sent', 1), then switch to the defaults of new rows.
    op.add_column("invitations", sa.Column("email_status", sa.String(), nullable=False, server_default="sent"))
    op.add_column("invitations", sa.Column("email_last_sent_at", sa.DateTime(), nullable=True))
    op.add_column("invitations", sa.Column("email_send_count", sa.Integer(), nullable=False, server_default="1"))
    op.add_column("invitations", sa.Column("email_last_error_code", sa.String(), nullable=True))
    op.add_column("invitations", sa.Column("pending_token_hash", sa.String(length=64), nullable=True))
    op.add_column("invitations", sa.Column("revoked_at", sa.DateTime(), nullable=True))
    op.add_column("invitations", sa.Column("revoked_by_user_id", sa.String(), nullable=True))
    op.add_column("invitations", sa.Column("accepted_user_id", sa.String(), nullable=True))
    op.add_column("invitations", sa.Column("invited_as_owner", sa.Boolean(), nullable=False,
                                           server_default=sa.false()))
    op.alter_column("invitations", "email_status", server_default="pending_send")
    op.alter_column("invitations", "email_send_count", server_default="0")
    op.create_foreign_key("fk_invitations_revoked_by_user_id", "invitations", "users",
                          ["revoked_by_user_id"], ["id"])
    op.create_foreign_key("fk_invitations_accepted_user_id", "invitations", "users",
                          ["accepted_user_id"], ["id"])

    bind.execute(sa.text("UPDATE invitations SET email_last_sent_at = created_at"))
    revoked = bind.execute(sa.text(
        "UPDATE invitations SET revoked_at = updated_at WHERE status = 'revoked'"
    )).rowcount
    accepted = bind.execute(sa.text("""
        UPDATE invitations i SET accepted_user_id = u.id
        FROM users u
        WHERE i.status = 'accepted' AND u.organization_id = i.organization_id AND u.email = i.email
    """)).rowcount
    log.info("doc 18: invitations revoked_at=%s accepted_user_id=%s", revoked, accepted)

    op.create_check_constraint(
        "ck_invitations_email_status", "invitations",
        "email_status IN ('pending_send', 'sent', 'failed', 'not_configured')",
    )
    op.create_index("ix_invitations_organization_status", "invitations", ["organization_id", "status"])

    # ── organization_settings: seats override and company caps ──────────────
    op.add_column("organization_settings", sa.Column("max_members", sa.Integer(), nullable=True))
    op.add_column("organization_settings", sa.Column("self_limits", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("organization_settings", "self_limits")
    op.drop_column("organization_settings", "max_members")

    op.drop_index("ix_invitations_organization_status", table_name="invitations")
    op.drop_constraint("ck_invitations_email_status", "invitations", type_="check")
    op.drop_constraint("fk_invitations_accepted_user_id", "invitations", type_="foreignkey")
    op.drop_constraint("fk_invitations_revoked_by_user_id", "invitations", type_="foreignkey")
    for column in ("invited_as_owner", "accepted_user_id", "revoked_by_user_id", "revoked_at",
                   "pending_token_hash", "email_last_error_code", "email_send_count",
                   "email_last_sent_at", "email_status"):
        op.drop_column("invitations", column)

    op.drop_constraint("fk_organizations_owner_user_id", "organizations", type_="foreignkey")
    op.drop_column("organizations", "owner_user_id")
