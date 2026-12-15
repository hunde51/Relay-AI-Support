from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin, make_id


class WebhookEndpointORM(TimestampMixin, Base):
    __tablename__ = "webhook_endpoints"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: make_id("WHK"))
    organization_id: Mapped[str] = mapped_column(ForeignKey("organizations.id"), nullable=False)
    url: Mapped[str] = mapped_column(String, nullable=False)
    events: Mapped[list] = mapped_column(JSON, nullable=False)    # catalog names (doc 17)
    # Kept in step with ``status`` (CHECK below): is_active == (status == 'active').
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    # Doc 17 lifecycle: active | paused | disabled | deleted.
    status: Mapped[str] = mapped_column(String(16), default="active", server_default="active", nullable=False)
    # production | test | all; new endpoints default to production, the migration set legacy ones to all.
    environment: Mapped[str] = mapped_column(
        String(16), default="production", server_default="production", nullable=False
    )
    description: Mapped[str | None] = mapped_column(String(200))
    # HMAC signing secret, Fernet-encrypted (app.core.encrypt, webhook label). Cleared on delete.
    secret_encrypted: Mapped[str | None] = mapped_column(Text)
    previous_secret_encrypted: Mapped[str | None] = mapped_column(Text)
    previous_secret_expires_at: Mapped[datetime | None] = mapped_column(DateTime)
    secret_rotated_at: Mapped[datetime | None] = mapped_column(DateTime)
    consecutive_failures: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    failing_since: Mapped[datetime | None] = mapped_column(DateTime)
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime)
    last_delivery_at: Mapped[datetime | None] = mapped_column(DateTime)
    disabled_at: Mapped[datetime | None] = mapped_column(DateTime)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime)

    deliveries: Mapped[list["WebhookDeliveryORM"]] = relationship(back_populates="endpoint")

    __table_args__ = (
        Index("ix_webhook_endpoints_organization_id", "organization_id"),
        CheckConstraint(
            "status IN ('active','paused','disabled','deleted')", name="ck_webhook_endpoints_status"
        ),
        CheckConstraint(
            "environment IN ('production','test','all')", name="ck_webhook_endpoints_environment"
        ),
        CheckConstraint(
            "(status = 'active' AND is_active) OR (status <> 'active' AND NOT is_active)",
            name="ck_webhook_endpoints_is_active",
        ),
        CheckConstraint("consecutive_failures >= 0", name="ck_webhook_endpoints_failures"),
    )


class WebhookDeliveryORM(Base):
    __tablename__ = "webhook_deliveries"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: make_id("WHD"))
    endpoint_id: Mapped[str] = mapped_column(ForeignKey("webhook_endpoints.id"), nullable=False)
    event_type: Mapped[str] = mapped_column(String, nullable=False)
    # Event id (EVT-…): the same for every endpoint and every retry; legacy rows "legacy:<id>".
    event_id: Mapped[str] = mapped_column(String(64), nullable=False)
    payload: Mapped[dict] = mapped_column(JSON, nullable=False)
    # pending | delivering | retrying | delivered | failed | canceled
    status: Mapped[str] = mapped_column(String, default="pending", nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    max_attempts: Mapped[int] = mapped_column(Integer, default=8, server_default="8", nullable=False)
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime)
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime)
    response_status: Mapped[int | None] = mapped_column(Integer)
    response_body: Mapped[str | None] = mapped_column(Text)   # at most 1 KB
    error_code: Mapped[str | None] = mapped_column(String(64))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)

    endpoint: Mapped["WebhookEndpointORM"] = relationship(back_populates="deliveries")

    __table_args__ = (
        Index("ix_webhook_deliveries_endpoint_id", "endpoint_id"),
        Index("ix_webhook_deliveries_endpoint_created", "endpoint_id", "created_at"),
        Index("ix_webhook_deliveries_status_next", "status", "next_attempt_at"),
        CheckConstraint(
            "status IN ('pending','delivering','retrying','delivered','failed','canceled')",
            name="ck_webhook_deliveries_status",
        ),
        CheckConstraint("attempts >= 0 AND max_attempts >= 1", name="ck_webhook_deliveries_attempts"),
    )


class WebhookDeliveryAttemptORM(Base):
    """One HTTP attempt of a delivery (doc 17)."""

    __tablename__ = "webhook_delivery_attempts"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: make_id("WHA"))
    delivery_id: Mapped[str] = mapped_column(ForeignKey("webhook_deliveries.id"), nullable=False)
    attempt: Mapped[int] = mapped_column(Integer, nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    response_status: Mapped[int | None] = mapped_column(Integer)
    error_code: Mapped[str | None] = mapped_column(String(64))
    response_excerpt: Mapped[str | None] = mapped_column(Text)   # at most 1 KB

    __table_args__ = (
        UniqueConstraint("delivery_id", "attempt", name="uq_webhook_delivery_attempts_delivery_attempt"),
    )
