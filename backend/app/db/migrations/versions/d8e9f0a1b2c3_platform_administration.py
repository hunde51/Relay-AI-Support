"""Platform administration: roles, sessions, MFA, invitations, approvals, append-only audit,
explicit closure states, legal hold, company exports, held inbound email

Revision ID: d8e9f0a1b2c3
Revises: c7d8e9f0a1b2
Create Date: 2026-12-16 12:00:00.000000

Doc 20. No row is deleted.

platform_admins
  - role (superadmin | operator | support | readonly, CHECK). Every existing admin becomes
    superadmin (they had full access before); ``permissions`` is kept but no longer read.
  - token_version, mfa_secret_encrypted, mfa_enabled_at, mfa_last_step, recovery_code_hashes,
    deactivated_at, password_changed_at.
  - emails are lowercased (skipped, with a warning, if that would collide); ``mfa_enabled`` is
    reset to false where no secret exists (the old flag was never backed by a factor).
platform_admin_invitations, platform_approvals (new)
platform_audit_logs
  - actor_admin_id nullable (failed logins with an unknown email), ip, user_agent, outcome CHECK,
    indexes (created_at), (outcome), (target_type, target_id).
  - PostgreSQL: trigger rejecting UPDATE and DELETE unless the session sets
    ``relayai.audit_retention = 'on'`` (the retention job only). Not created on SQLite.
organizations
  - status CHECK (active, suspended, closing, closed); closure_scheduled_for, closed_at,
    suspended_customer_message, legal_hold (default false).
  - Organizations that the old rule treated as closed (status not active with a closure request)
    become ``closing`` with closure_scheduled_for = closure request + 30 days. Their ids are
    logged. A date already in the past means final closure at the next maintenance run.
  - Any other status outside the CHECK becomes ``suspended`` (logged).
organization_exports (new)
email_messages
  - inbound_status ('org_suspended' for mail received while the company was suspended).

Downgrade refuses while any organization is closing or closed (their state can't be expressed
by the old schema). It keeps platform_audit_logs.actor_admin_id nullable when anonymous rows
exist (they are not deleted).
"""
import logging

import sqlalchemy as sa
from alembic import op

revision = "d8e9f0a1b2c3"
down_revision = "c7d8e9f0a1b2"
branch_labels = None
depends_on = None

log = logging.getLogger("alembic.runtime.migration")

ROLES = "'superadmin','operator','support','readonly'"

TRIGGER_FN = """
CREATE OR REPLACE FUNCTION platform_audit_logs_append_only() RETURNS trigger AS $$
BEGIN
    IF coalesce(current_setting('relayai.audit_retention', true), '') = 'on' THEN
        IF TG_OP = 'DELETE' THEN
            RETURN OLD;
        END IF;
        RETURN NEW;
    END IF;
    RAISE EXCEPTION 'platform_audit_logs is append-only (% refused)', TG_OP
        USING ERRCODE = 'insufficient_privilege';
END
$$ LANGUAGE plpgsql
"""
TRIGGER = """
CREATE TRIGGER trg_platform_audit_logs_append_only
BEFORE UPDATE OR DELETE ON platform_audit_logs
FOR EACH ROW EXECUTE FUNCTION platform_audit_logs_append_only()
"""


def _is_pg() -> bool:
    return op.get_bind().dialect.name == "postgresql"


def upgrade() -> None:
    bind = op.get_bind()

    # ── platform_admins ──────────────────────────────────────────────────────
    op.add_column("platform_admins", sa.Column("role", sa.String(16), nullable=False, server_default="readonly"))
    op.add_column("platform_admins", sa.Column("token_version", sa.Integer(), nullable=False, server_default="0"))
    for name, col in (
        ("mfa_secret_encrypted", sa.Text()),
        ("mfa_enabled_at", sa.DateTime()),
        ("mfa_last_step", sa.BigInteger()),
        ("recovery_code_hashes", sa.JSON()),
        ("deactivated_at", sa.DateTime()),
        ("password_changed_at", sa.DateTime()),
    ):
        op.add_column("platform_admins", sa.Column(name, col, nullable=True))
    promoted = bind.execute(sa.text("UPDATE platform_admins SET role = 'superadmin'")).rowcount
    log.info("doc 20: %s existing platform admin(s) set to superadmin", promoted)
    reset = bind.execute(sa.text(
        "UPDATE platform_admins SET mfa_enabled = false WHERE mfa_enabled = true AND mfa_secret_encrypted IS NULL"
    )).rowcount
    if reset:
        log.warning("doc 20: mfa_enabled reset on %s admin(s) without an MFA secret", reset)
    collisions = bind.execute(sa.text(
        "SELECT lower(email) FROM platform_admins GROUP BY lower(email) HAVING count(*) > 1"
    )).scalars().all()
    if collisions:
        log.warning("doc 20: %s platform admin email(s) differ only by case; left unchanged", len(collisions))
    bind.execute(sa.text(
        "UPDATE platform_admins SET email = lower(trim(email)) WHERE email <> lower(trim(email)) "
        "AND lower(trim(email)) NOT IN (SELECT lower(email) FROM platform_admins GROUP BY lower(email) "
        "HAVING count(*) > 1)"
    ))
    op.create_check_constraint("ck_platform_admins_role", "platform_admins", f"role IN ({ROLES})")

    # ── platform_admin_invitations ───────────────────────────────────────────
    op.create_table(
        "platform_admin_invitations",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("email", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("role", sa.String(16), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False),
        sa.Column("invited_by_admin_id", sa.String(), sa.ForeignKey("platform_admins.id"), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.Column("accepted_at", sa.DateTime(), nullable=True),
        sa.Column("accepted_admin_id", sa.String(), sa.ForeignKey("platform_admins.id"), nullable=True),
        sa.Column("revoked_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("token_hash"),
        sa.CheckConstraint(f"role IN ({ROLES})", name="ck_platform_admin_invitations_role"),
    )
    op.create_index("ix_platform_admin_invitations_email", "platform_admin_invitations", ["email"])

    # ── platform_approvals ───────────────────────────────────────────────────
    op.create_table(
        "platform_approvals",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("action", sa.String(64), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("target_type", sa.String(32), nullable=False),
        sa.Column("target_id", sa.String(), nullable=False),
        sa.Column("company_id", sa.String(), sa.ForeignKey("organizations.id"), nullable=True),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("mode", sa.String(16), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("requested_by", sa.String(), sa.ForeignKey("platform_admins.id"), nullable=False),
        sa.Column("approved_by", sa.String(), sa.ForeignKey("platform_admins.id"), nullable=True),
        sa.Column("decided_by", sa.String(), sa.ForeignKey("platform_admins.id"), nullable=True),
        sa.Column("expires_at", sa.DateTime(), nullable=True),
        sa.Column("execute_after", sa.DateTime(), nullable=True),
        sa.Column("decided_at", sa.DateTime(), nullable=True),
        sa.Column("executed_at", sa.DateTime(), nullable=True),
        sa.Column("result", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint(
            "status IN ('pending','approved','rejected','expired','executed','scheduled','canceled','failed')",
            name="ck_platform_approvals_status",
        ),
        sa.CheckConstraint("mode IN ('approval','delay')", name="ck_platform_approvals_mode"),
    )
    op.create_index("ix_platform_approvals_status", "platform_approvals", ["status", "created_at"])

    # ── platform_audit_logs ──────────────────────────────────────────────────
    op.alter_column("platform_audit_logs", "actor_admin_id", existing_type=sa.String(), nullable=True)
    op.add_column("platform_audit_logs", sa.Column("ip", sa.String(64), nullable=True))
    op.add_column("platform_audit_logs", sa.Column("user_agent", sa.String(256), nullable=True))
    bad_outcomes = bind.execute(sa.text(
        "SELECT count(*) FROM platform_audit_logs WHERE outcome NOT IN ('success','refused','failed')"
    )).scalar_one()
    if bad_outcomes:
        raise RuntimeError(f"doc 20: {bad_outcomes} platform audit row(s) have an unknown outcome; "
                           "the append-only rule forbids rewriting them. Resolve manually first.")
    op.create_check_constraint("ck_platform_audit_logs_outcome", "platform_audit_logs",
                               "outcome IN ('success','refused','failed')")
    op.create_index("ix_platform_audit_logs_created_at", "platform_audit_logs", ["created_at"])
    op.create_index("ix_platform_audit_logs_outcome", "platform_audit_logs", ["outcome"])
    op.create_index("ix_platform_audit_logs_target", "platform_audit_logs", ["target_type", "target_id"])
    if _is_pg():
        op.execute(TRIGGER_FN)
        op.execute(TRIGGER)

    # ── organizations ────────────────────────────────────────────────────────
    op.add_column("organizations", sa.Column("closure_scheduled_for", sa.DateTime(), nullable=True))
    op.add_column("organizations", sa.Column("closed_at", sa.DateTime(), nullable=True))
    op.add_column("organizations", sa.Column("suspended_customer_message", sa.String(1000), nullable=True))
    op.add_column("organizations", sa.Column("legal_hold", sa.Boolean(), nullable=False, server_default=sa.false()))

    implicit = bind.execute(sa.text(
        "SELECT id, closure_requested_at FROM organizations "
        "WHERE status <> 'active' AND closure_requested_at IS NOT NULL ORDER BY id"
    )).all()
    for org_id, requested_at in implicit:
        bind.execute(sa.text(
            "UPDATE organizations SET status = 'closing', closure_scheduled_for = :when, "
            "suspended_at = coalesce(suspended_at, :requested) WHERE id = :id"
        ), {"when": requested_at + _thirty_days(), "requested": requested_at, "id": org_id})
    if implicit:
        log.warning("doc 20: %s organization(s) mapped to closing (implicit closure): %s",
                    len(implicit), ", ".join(f"{i} (final closure {r + _thirty_days():%Y-%m-%d})" for i, r in implicit))
    else:
        log.info("doc 20: no organization was implicitly closed")
    others = bind.execute(sa.text(
        "SELECT id, status FROM organizations WHERE status NOT IN ('active','suspended','closing','closed')"
    )).all()
    if others:
        bind.execute(sa.text(
            "UPDATE organizations SET status = 'suspended', suspended_at = coalesce(suspended_at, CURRENT_TIMESTAMP) "
            "WHERE status NOT IN ('active','suspended','closing','closed')"
        ))
        log.warning("doc 20: %s organization(s) with an unknown status set to suspended: %s",
                    len(others), ", ".join(f"{i} (was {s})" for i, s in others))
    op.create_check_constraint("ck_organizations_status", "organizations",
                               "status IN ('active','suspended','closing','closed')")

    # ── organization_exports ─────────────────────────────────────────────────
    op.create_table(
        "organization_exports",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("organization_id", sa.String(), sa.ForeignKey("organizations.id"), nullable=False),
        sa.Column("requested_by_user_id", sa.String(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("storage_key", sa.String(), nullable=True),
        sa.Column("size_bytes", sa.BigInteger(), nullable=True),
        sa.Column("counts", sa.JSON(), nullable=True),
        sa.Column("error_code", sa.String(64), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("completed_at", sa.DateTime(), nullable=True),
        sa.Column("expires_at", sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint("status IN ('queued','running','ready','failed','expired')",
                           name="ck_organization_exports_status"),
    )
    op.create_index("ix_organization_exports_org_created", "organization_exports", ["organization_id", "created_at"])

    # ── email_messages ───────────────────────────────────────────────────────
    op.add_column("email_messages", sa.Column("inbound_status", sa.String(32), nullable=True))


def _thirty_days():
    from datetime import timedelta

    return timedelta(days=30)


def downgrade() -> None:
    bind = op.get_bind()
    blocked = bind.execute(sa.text(
        "SELECT count(*) FROM organizations WHERE status IN ('closing','closed')"
    )).scalar_one()
    if blocked:
        raise RuntimeError(
            f"doc 20 downgrade refused: {blocked} organization(s) are closing or closed. Cancel the "
            "closures (or accept the loss of the closure state explicitly) before downgrading."
        )

    op.drop_column("email_messages", "inbound_status")

    op.drop_index("ix_organization_exports_org_created", table_name="organization_exports")
    op.drop_table("organization_exports")

    op.drop_constraint("ck_organizations_status", "organizations", type_="check")
    for name in ("legal_hold", "suspended_customer_message", "closed_at", "closure_scheduled_for"):
        op.drop_column("organizations", name)

    if _is_pg():
        op.execute("DROP TRIGGER IF EXISTS trg_platform_audit_logs_append_only ON platform_audit_logs")
        op.execute("DROP FUNCTION IF EXISTS platform_audit_logs_append_only()")
    op.drop_index("ix_platform_audit_logs_target", table_name="platform_audit_logs")
    op.drop_index("ix_platform_audit_logs_outcome", table_name="platform_audit_logs")
    op.drop_index("ix_platform_audit_logs_created_at", table_name="platform_audit_logs")
    op.drop_constraint("ck_platform_audit_logs_outcome", "platform_audit_logs", type_="check")
    op.drop_column("platform_audit_logs", "user_agent")
    op.drop_column("platform_audit_logs", "ip")
    anonymous = bind.execute(sa.text(
        "SELECT count(*) FROM platform_audit_logs WHERE actor_admin_id IS NULL"
    )).scalar_one()
    if anonymous:
        log.warning("doc 20 downgrade: %s anonymous audit row(s) kept; actor_admin_id stays nullable", anonymous)
    else:
        op.alter_column("platform_audit_logs", "actor_admin_id", existing_type=sa.String(), nullable=False)

    op.drop_index("ix_platform_approvals_status", table_name="platform_approvals")
    op.drop_table("platform_approvals")
    op.drop_index("ix_platform_admin_invitations_email", table_name="platform_admin_invitations")
    op.drop_table("platform_admin_invitations")

    op.drop_constraint("ck_platform_admins_role", "platform_admins", type_="check")
    for name in ("password_changed_at", "deactivated_at", "recovery_code_hashes", "mfa_last_step",
                 "mfa_enabled_at", "mfa_secret_encrypted", "token_version", "role"):
        op.drop_column("platform_admins", name)
