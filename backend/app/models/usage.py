"""Usage ledger and aggregates (doc 16).

- ``usage_events`` is the ledger for tickets, AI runs and adjustments: one row per counted thing,
  unique per (organization, event type, idempotency key), so a retry never counts twice.
- ``api_request_logs`` is the ledger for API requests (one row per request, ``billable`` flag).
- ``usage_records`` holds the production (billable) totals per period, updated in the same
  transaction as the ledger row.
"""

from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, make_id, utc_now

Money = Numeric(12, 6, asdecimal=True)


class UsageRecordORM(Base):
    __tablename__ = "usage_records"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: make_id("USG"))
    organization_id: Mapped[str] = mapped_column(ForeignKey("organizations.id"), nullable=False)
    period: Mapped[str] = mapped_column(String(7), nullable=False)
    tickets_created: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    ai_runs_executed: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    llm_prompt_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    llm_completion_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    llm_cost_usd: Mapped[Decimal] = mapped_column(Money, default=Decimal("0"), nullable=False)
    api_requests: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now, onupdate=utc_now, nullable=False)

    __table_args__ = (
        UniqueConstraint("organization_id", "period", name="uq_usage_records_org_period"),
        Index("ix_usage_records_organization_id", "organization_id"),
        Index("ix_usage_records_period", "period"),
        CheckConstraint(
            "tickets_created >= 0 AND ai_runs_executed >= 0 AND llm_prompt_tokens >= 0 "
            "AND llm_completion_tokens >= 0 AND llm_cost_usd >= 0 AND api_requests >= 0",
            name="ck_usage_records_non_negative",
        ),
    )


class UsageEventORM(Base):
    __tablename__ = "usage_events"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: make_id("UGE"))
    organization_id: Mapped[str] = mapped_column(ForeignKey("organizations.id"), nullable=False)
    event_type: Mapped[str] = mapped_column(String, nullable=False)
    resource_id: Mapped[str | None] = mapped_column(String)
    environment: Mapped[str] = mapped_column(
        String(16), nullable=False, default="production", server_default=text("'production'")
    )
    billable: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default=text("true"))
    period: Mapped[str] = mapped_column(String(7), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(200), nullable=False)
    prompt_tokens: Mapped[int | None] = mapped_column(Integer)
    completion_tokens: Mapped[int | None] = mapped_column(Integer)
    cost_usd: Mapped[Decimal | None] = mapped_column(Money)
    cost_status: Mapped[str | None] = mapped_column(String(16))
    metadata_json: Mapped[dict | None] = mapped_column("metadata", JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now, nullable=False)

    __table_args__ = (
        Index("ix_usage_events_organization_id", "organization_id"),
        Index("ix_usage_events_created_at", "created_at"),
        Index("ix_usage_events_org_period", "organization_id", "period"),
        UniqueConstraint(
            "organization_id", "event_type", "idempotency_key", name="uq_usage_events_org_type_key"
        ),
        CheckConstraint("environment IN ('test', 'production')", name="ck_usage_events_environment"),
        CheckConstraint(
            "(prompt_tokens IS NULL OR prompt_tokens >= 0) "
            "AND (completion_tokens IS NULL OR completion_tokens >= 0) "
            "AND (cost_usd IS NULL OR cost_usd >= 0)",
            name="ck_usage_events_non_negative",
        ),
        CheckConstraint(
            "cost_status IS NULL OR cost_status IN ('priced', 'unpriced')", name="ck_usage_events_cost_status"
        ),
    )


class ModelPriceORM(Base):
    """LLM price list. A price change is a new row; past rows are never edited."""

    __tablename__ = "model_prices"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: make_id("PRC"))
    model: Mapped[str] = mapped_column(String(100), nullable=False)
    input_per_1m: Mapped[Decimal] = mapped_column(Money, nullable=False)
    output_per_1m: Mapped[Decimal] = mapped_column(Money, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False, default="USD", server_default=text("'USD'"))
    effective_from: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    effective_to: Mapped[datetime | None] = mapped_column(DateTime)
    source: Mapped[str | None] = mapped_column(Text)
    created_by: Mapped[str | None] = mapped_column(String)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now, nullable=False)

    __table_args__ = (
        UniqueConstraint("model", "effective_from", name="uq_model_prices_model_from"),
        CheckConstraint("input_per_1m >= 0 AND output_per_1m >= 0", name="ck_model_prices_non_negative"),
        CheckConstraint(
            "effective_to IS NULL OR effective_to > effective_from", name="ck_model_prices_window"
        ),
    )
