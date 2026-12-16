"""Platform admin identity, sessions, invitations, approvals and audit models (doc 20)."""
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    JSON,
    String,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, make_id, utc_now

_ROLES = "'superadmin','operator','support','readonly'"


class PlatformAdminORM(TimestampMixin, Base):
    """Separate global principal for RelayAI platform operators.

    Never shares identity with customer-company UserORM records. Never hard-deleted
    (audit entries keep pointing at it); deactivation sets ``is_active = false``.
    """
    __tablename__ = "platform_admins"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: make_id("PA"))
    email: Mapped[str] = mapped_column(String, nullable=False, unique=True, index=True)
    name: Mapped[str] = mapped_column(String, nullable=False)
    password_hash: Mapped[str] = mapped_column(String, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    # Doc 20: legacy list, no longer read (the role decides); dropped in a later cleanup.
    permissions: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    role: Mapped[str] = mapped_column(String(16), default="readonly", server_default="readonly", nullable=False)
    # Bumped by logout, deactivation, role change and password change: every older token dies.
    token_version: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # Kept for compatibility; mfa_enabled_at is the source of truth.
    mfa_enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    mfa_secret_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    mfa_enabled_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # Last accepted TOTP time step (replay protection).
    mfa_last_step: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    recovery_code_hashes: Mapped[list | None] = mapped_column(JSON, nullable=True)
    deactivated_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    password_changed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    __table_args__ = (
        CheckConstraint(f"role IN ({_ROLES})", name="ck_platform_admins_role"),
    )


class PlatformAdminInvitationORM(Base):
    """Invitation of a new platform admin: hashed token, 72 h."""
    __tablename__ = "platform_admin_invitations"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: make_id("PAI"))
    email: Mapped[str] = mapped_column(String, nullable=False)
    name: Mapped[str] = mapped_column(String, nullable=False)
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    invited_by_admin_id: Mapped[str] = mapped_column(ForeignKey("platform_admins.id"), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    accepted_admin_id: Mapped[str | None] = mapped_column(ForeignKey("platform_admins.id"), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now, nullable=False)

    __table_args__ = (
        CheckConstraint(f"role IN ({_ROLES})", name="ck_platform_admin_invitations_role"),
        Index("ix_platform_admin_invitations_email", "email"),
    )


class PlatformApprovalORM(Base):
    """A two-person approval (or, with one active superadmin, a delayed action) (doc 20)."""
    __tablename__ = "platform_approvals"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: make_id("PAP"))
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    payload: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    target_type: Mapped[str] = mapped_column(String(32), nullable=False)
    target_id: Mapped[str] = mapped_column(String, nullable=False)
    company_id: Mapped[str | None] = mapped_column(ForeignKey("organizations.id"), nullable=True)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    mode: Mapped[str] = mapped_column(String(16), nullable=False)  # approval | delay
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    requested_by: Mapped[str] = mapped_column(ForeignKey("platform_admins.id"), nullable=False)
    approved_by: Mapped[str | None] = mapped_column(ForeignKey("platform_admins.id"), nullable=True)
    decided_by: Mapped[str | None] = mapped_column(ForeignKey("platform_admins.id"), nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    execute_after: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    executed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    result: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now, nullable=False)

    __table_args__ = (
        CheckConstraint(
            "status IN ('pending','approved','rejected','expired','executed','scheduled','canceled','failed')",
            name="ck_platform_approvals_status",
        ),
        CheckConstraint("mode IN ('approval','delay')", name="ck_platform_approvals_mode"),
        Index("ix_platform_approvals_status", "status", "created_at"),
    )


class PlatformAuditLogORM(Base):
    """Append-only platform-level audit trail (doc 20).

    Separate from tenant AuditLogORM. Never stores API secrets, passwords or customer content.
    On PostgreSQL a trigger rejects UPDATE and DELETE unless the retention job sets
    ``relayai.audit_retention = 'on'``; a session-level guard does the same everywhere.
    ``actor_admin_id`` is NULL only for anonymous events (a failed login with an unknown email).
    """
    __tablename__ = "platform_audit_logs"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: make_id("PAL"))
    actor_admin_id: Mapped[str | None] = mapped_column(
        ForeignKey("platform_admins.id"), nullable=True
    )
    action: Mapped[str] = mapped_column(String, nullable=False)
    target_type: Mapped[str] = mapped_column(String, nullable=False)
    target_id: Mapped[str] = mapped_column(String, nullable=False)
    company_id: Mapped[str | None] = mapped_column(
        ForeignKey("organizations.id"), nullable=True
    )
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    before_state: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    after_state: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    request_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    outcome: Mapped[str] = mapped_column(String, default="success", nullable=False)
    ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    user_agent: Mapped[str | None] = mapped_column(String(256), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now, nullable=False)

    __table_args__ = (
        Index("ix_platform_audit_logs_actor_created", "actor_admin_id", "created_at"),
        Index("ix_platform_audit_logs_company_id", "company_id"),
        Index("ix_platform_audit_logs_action", "action"),
        Index("ix_platform_audit_logs_created_at", "created_at"),
        Index("ix_platform_audit_logs_outcome", "outcome"),
        Index("ix_platform_audit_logs_target", "target_type", "target_id"),
        CheckConstraint("outcome IN ('success','refused','failed')", name="ck_platform_audit_logs_outcome"),
    )
