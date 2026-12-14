from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, JSON, String, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin, make_id

# Partial unique indexes (doc 15): merged and erased rows keep their values but
# never block a live customer with the same email / external id.
_LIVE_EMAIL = "status <> 'erased' AND status <> 'merged'"
_LIVE_EXTERNAL_ID = "external_id IS NOT NULL AND status IN ('active', 'archived')"


class CustomerORM(TimestampMixin, Base):
    __tablename__ = "customers"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: make_id("CUS"))
    organization_id: Mapped[str] = mapped_column(ForeignKey("organizations.id"), nullable=False)
    environment: Mapped[str] = mapped_column(String(16), nullable=False, default="production",
                                             server_default="production")
    name: Mapped[str] = mapped_column(String, nullable=False)
    email: Mapped[str] = mapped_column(String, nullable=False)
    external_id: Mapped[str | None] = mapped_column(String)
    company: Mapped[str | None] = mapped_column(String)
    metadata_json: Mapped[dict | None] = mapped_column("metadata", JSON)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active", server_default="active")
    merged_into_id: Mapped[str | None] = mapped_column(ForeignKey("customers.id"))
    archived_at: Mapped[datetime | None] = mapped_column(DateTime)
    erased_at: Mapped[datetime | None] = mapped_column(DateTime)

    organization: Mapped["OrganizationORM"] = relationship(back_populates="customers")
    tickets: Mapped[list["TicketORM"]] = relationship(back_populates="customer")

    __table_args__ = (
        Index("ix_customers_organization_id", "organization_id"),
        Index("ix_customers_org_status", "organization_id", "status"),
        Index(
            "uq_customers_org_env_email", "organization_id", "environment", "email", unique=True,
            postgresql_where=text(_LIVE_EMAIL), sqlite_where=text(_LIVE_EMAIL),
        ),
        Index(
            "uq_customers_org_env_external_id", "organization_id", "environment", "external_id", unique=True,
            postgresql_where=text(_LIVE_EXTERNAL_ID), sqlite_where=text(_LIVE_EXTERNAL_ID),
        ),
        CheckConstraint("status IN ('active', 'archived', 'merged', 'erased')", name="ck_customers_status"),
        CheckConstraint("environment IN ('test', 'production')", name="ck_customers_environment"),
        CheckConstraint(
            "(status = 'merged' AND merged_into_id IS NOT NULL) OR (status <> 'merged' AND merged_into_id IS NULL)",
            name="ck_customers_merged_into",
        ),
    )


from app.models.org import OrganizationORM  # noqa: E402
from app.models.ticket import TicketORM  # noqa: E402
