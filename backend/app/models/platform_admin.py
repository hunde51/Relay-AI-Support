"""Platform admin identity, sessions, and audit models."""
from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, JSON, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, make_id, utc_now


class PlatformAdminORM(TimestampMixin, Base):
    """Separate global principal for RelayAI platform operators.

    Never shares identity with customer-company UserORM records.
    Provisioned only through a controlled bootstrap procedure.
    """
    __tablename__ = "platform_admins"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: make_id("PA"))
    email: Mapped[str] = mapped_column(String, nullable=False, unique=True, index=True)
    name: Mapped[str] = mapped_column(String, nullable=False)
    password_hash: Mapped[str] = mapped_column(String, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    permissions: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # MFA placeholder — enforced by policy, not wired to a provider in this phase
    mfa_enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)


class PlatformAuditLogORM(Base):
    """Append-only platform-level audit trail for operator actions.

    Separate from tenant AuditLogORM. Never stores API secrets or
    unrestricted customer payloads.
    """
    __tablename__ = "platform_audit_logs"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: make_id("PAL"))
    actor_admin_id: Mapped[str] = mapped_column(
        ForeignKey("platform_admins.id"), nullable=False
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
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now, nullable=False)

    __table_args__ = (
        Index("ix_platform_audit_logs_actor_created", "actor_admin_id", "created_at"),
        Index("ix_platform_audit_logs_company_id", "company_id"),
        Index("ix_platform_audit_logs_action", "action"),
    )
