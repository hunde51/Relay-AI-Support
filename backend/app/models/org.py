from datetime import datetime

from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, Index, JSON, Integer, String, UniqueConstraint, false
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin, make_id


class OrganizationORM(TimestampMixin, Base):
    __tablename__ = "organizations"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: make_id("ORG"))
    name: Mapped[str] = mapped_column(String, nullable=False)
    slug: Mapped[str] = mapped_column(String, nullable=False, unique=True, index=True)
    plan: Mapped[str] = mapped_column(String, default="starter", nullable=False)
    region: Mapped[str] = mapped_column(String, default="local", nullable=False)
    # Lifecycle status added in Phase 3
    status: Mapped[str] = mapped_column(String, default="active", nullable=False, index=True)
    suspended_reason: Mapped[str | None] = mapped_column(String, nullable=True)
    suspended_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    suspended_by_admin_id: Mapped[str | None] = mapped_column(String, nullable=True)
    # Closure is a *request* recorded by a company admin; final closure or
    # deletion is a platform-admin decision. Nothing is destroyed here.
    closure_requested_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    closure_requested_by_user_id: Mapped[str | None] = mapped_column(String, nullable=True)
    closure_reason: Mapped[str | None] = mapped_column(String, nullable=True)
    # Company owner (doc 18): always an active admin of this organization. Nullable only for
    # legacy organizations without an active admin; the platform reassigns it (rescue).
    # use_alter: users.organization_id → organizations and this column form a cycle.
    owner_user_id: Mapped[str | None] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT", use_alter=True, name="fk_organizations_owner_user_id"),
        nullable=True,
    )
    # Billing (doc 19). billing_source decides who may change the plan: "manual" = only the
    # platform admin (Stripe events are recorded and ignored), "stripe" = Stripe subscription
    # state. subscription_* mirror the last applied Stripe state; billing_state_at is the
    # Stripe ``created`` time of that event (older events are stale).
    billing_source: Mapped[str] = mapped_column(String(16), default="manual", server_default="manual",
                                                nullable=False)
    stripe_customer_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    stripe_subscription_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    subscription_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    current_period_end: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    trial_end: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    grace_until: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    billing_state_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # Doc 20: explicit closure. closing = final closure scheduled for closure_scheduled_for (access
    # blocked as for suspension); closed = finalized tombstone (closed_at). The customer-facing
    # suspension message is separate from the internal suspended_reason.
    closure_scheduled_for: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    suspended_customer_message: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    # Legal hold (superadmin): blocks closure purges and audit-log retention for this company.
    legal_hold: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false(), nullable=False)

    __table_args__ = (
        CheckConstraint("status IN ('active','suspended','closing','closed')", name="ck_organizations_status"),
        CheckConstraint("billing_source IN ('manual','stripe')", name="ck_organizations_billing_source"),
        CheckConstraint(
            "subscription_status IS NULL OR subscription_status IN ('trialing','active','past_due','unpaid',"
            "'canceled','incomplete','incomplete_expired','paused')",
            name="ck_organizations_subscription_status",
        ),
        UniqueConstraint("stripe_customer_id", name="uq_organizations_stripe_customer_id"),
    )

    users: Mapped[list["UserORM"]] = relationship(
        back_populates="organization", foreign_keys="UserORM.organization_id"
    )
    customers: Mapped[list["CustomerORM"]] = relationship(back_populates="organization")
    tickets: Mapped[list["TicketORM"]] = relationship(back_populates="organization")


class UserORM(TimestampMixin, Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: make_id("USR"))
    organization_id: Mapped[str] = mapped_column(ForeignKey("organizations.id"), nullable=False)
    name: Mapped[str] = mapped_column(String, nullable=False)
    email: Mapped[str] = mapped_column(String, nullable=False)
    role: Mapped[str] = mapped_column(String, default="viewer", nullable=False, server_default="viewer")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    # Soft removal: the row is kept for history (FKs from tickets, audit logs,
    # API keys...), the account can never sign in or be reactivated again.
    removed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    password_hash: Mapped[str | None] = mapped_column(String, nullable=True)
    # JWT security version — incremented to invalidate outstanding tokens
    token_version: Mapped[int] = mapped_column(Integer, default=0, nullable=False, server_default="0")
    # When the user proved they own ``email`` (verification link, invitation
    # link or password-reset link). NULL = not proven yet.
    email_verified_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    organization: Mapped["OrganizationORM"] = relationship(back_populates="users", foreign_keys=[organization_id])

    __table_args__ = (
        UniqueConstraint("organization_id", "email", name="uq_users_organization_email"),
        # Global email uniqueness — login resolves email -> exactly one user
        Index("ix_users_email_unique", "email", unique=True),
        Index("ix_users_organization_id", "organization_id"),
        CheckConstraint("role IN ('admin', 'developer', 'viewer')", name="ck_users_role"),
    )


class RefreshSessionORM(TimestampMixin, Base):
    """Rotating refresh-token sessions. Only hashes are stored."""

    __tablename__ = "refresh_sessions"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: make_id("RSN"))
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    organization_id: Mapped[str] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False)
    token_hash: Mapped[str] = mapped_column(String, nullable=False, unique=True, index=True)
    status: Mapped[str] = mapped_column(String, default="active", nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    rotated_from: Mapped[str | None] = mapped_column(String, nullable=True)
    # When the user signed in; copied on every rotation (absolute lifetime).
    signed_in_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    __table_args__ = (
        Index("ix_refresh_sessions_user_id", "user_id"),
        Index("ix_refresh_sessions_organization_id", "organization_id"),
    )


class OrganizationSettingsORM(TimestampMixin, Base):
    __tablename__ = "organization_settings"

    organization_id: Mapped[str] = mapped_column(ForeignKey("organizations.id"), primary_key=True)
    ai_enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    # Automatic execution of AI proposals: on by default; the AI answers when it is ≥ 70 % sure.
    auto_resolve_enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    human_approval_threshold: Mapped[str] = mapped_column(String, default="0.70", nullable=False)
    monthly_ticket_limit: Mapped[int | None] = mapped_column(Integer, nullable=True)
    api_rate_limit: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Doc 16: billable /v1 requests per calendar month (None = plan default; plans default to unlimited).
    monthly_api_request_limit: Mapped[int | None] = mapped_column(Integer, nullable=True)
    max_knowledge_docs: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Doc 18: the five limit columns above plus max_members are PLATFORM overrides of the plan
    # defaults (written only by platform-admin endpoints). Company caps below the entitlement
    # live in ``self_limits`` ({limit_key: int}), written only by the company owner.
    max_members: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Doc 19: successful production AI runs per calendar month (platform override).
    monthly_ai_run_limit: Mapped[int | None] = mapped_column(Integer, nullable=True)
    self_limits: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    settings: Mapped[dict | None] = mapped_column(JSON)


class NotificationSettingsORM(TimestampMixin, Base):
    __tablename__ = "notification_settings"

    organization_id: Mapped[str] = mapped_column(ForeignKey("organizations.id"), primary_key=True)
    email_digest_enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    slack_alerts_enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    sms_incidents_enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    settings: Mapped[dict | None] = mapped_column(JSON)


class IntegrationORM(TimestampMixin, Base):
    __tablename__ = "integrations"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: make_id("INT"))
    organization_id: Mapped[str] = mapped_column(ForeignKey("organizations.id"), nullable=False)
    provider: Mapped[str] = mapped_column(String, nullable=False)
    status: Mapped[str] = mapped_column(String, default="disabled", nullable=False)
    config: Mapped[dict | None] = mapped_column(JSON)

    __table_args__ = (
        UniqueConstraint("organization_id", "provider", name="uq_integrations_organization_provider"),
    )


# forward-reference imports resolved at module level
from app.models.customer import CustomerORM  # noqa: E402
from app.models.ticket import TicketORM  # noqa: E402
