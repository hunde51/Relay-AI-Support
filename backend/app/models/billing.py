"""Billing records (doc 19).

- ``stripe_events``: every verified Stripe webhook event, unique by Stripe's event id, so a
  redelivery is answered ``duplicate`` and applied once. Kept 90 days (maintenance).
- ``usage_alerts``: one row per (organization, period, metric, threshold) so each usage alert
  (80 %, 100 %, soft overage, over limit, AI cost) fires once per period, even under concurrency.
"""

from datetime import datetime

from sqlalchemy import JSON, CheckConstraint, DateTime, Float, ForeignKey, Index, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, make_id, utc_now


class StripeEventORM(Base):
    __tablename__ = "stripe_events"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: make_id("SEV"))
    event_id: Mapped[str] = mapped_column(String(255), nullable=False)
    type: Mapped[str] = mapped_column(String(128), nullable=False)
    stripe_created_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    organization_id: Mapped[str | None] = mapped_column(ForeignKey("organizations.id"), nullable=True)
    received_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now, nullable=False)
    processed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="received")
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    payload: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    __table_args__ = (
        UniqueConstraint("event_id", name="uq_stripe_events_event_id"),
        CheckConstraint(
            "status IN ('received','processed','duplicate','stale','ignored_manual','ignored_unhandled','failed')",
            name="ck_stripe_events_status",
        ),
        Index("ix_stripe_events_organization_id", "organization_id"),
        Index("ix_stripe_events_received_at", "received_at"),
    )


class UsageAlertORM(Base):
    __tablename__ = "usage_alerts"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: make_id("UAL"))
    organization_id: Mapped[str] = mapped_column(ForeignKey("organizations.id"), nullable=False)
    period: Mapped[str] = mapped_column(String(7), nullable=False)
    metric: Mapped[str] = mapped_column(String(32), nullable=False)
    threshold: Mapped[str] = mapped_column(String(32), nullable=False)
    used: Mapped[float | None] = mapped_column(Float, nullable=True)
    limit_value: Mapped[float | None] = mapped_column(Float, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now, nullable=False)

    __table_args__ = (
        UniqueConstraint("organization_id", "period", "metric", "threshold", name="uq_usage_alerts_once"),
        Index("ix_usage_alerts_metric_period", "metric", "period"),
    )
