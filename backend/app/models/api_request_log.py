from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, Integer, String, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, make_id, utc_now


class ApiRequestLogORM(Base):
    __tablename__ = "api_request_logs"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: make_id("REQ"))
    organization_id: Mapped[str] = mapped_column(ForeignKey("organizations.id"), nullable=False)
    api_key_id: Mapped[str | None] = mapped_column(ForeignKey("api_keys.id"), nullable=True)
    request_id: Mapped[str] = mapped_column(String(32), nullable=False)
    method: Mapped[str] = mapped_column(String(12), nullable=False)
    path: Mapped[str] = mapped_column(String, nullable=False)
    status_code: Mapped[int] = mapped_column(Integer, nullable=False)
    latency_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    error_code: Mapped[str | None] = mapped_column(String, nullable=True)
    environment: Mapped[str | None] = mapped_column(String, nullable=True)
    # Doc 16: production key, status not 5xx and not 429 (``usage_policy.is_billable_request``).
    billable: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("false"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now, nullable=False)

    __table_args__ = (
        Index("ix_api_request_logs_org_created", "organization_id", "created_at"),
        Index("ix_api_request_logs_api_key_id", "api_key_id"),
        Index("ix_api_request_logs_org_billable_created", "organization_id", "billable", "created_at"),
        UniqueConstraint("request_id", name="uq_api_request_logs_request_id"),
    )
