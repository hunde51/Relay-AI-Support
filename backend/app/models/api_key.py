from datetime import datetime

from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, Index, JSON, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin, make_id


class ApiKeyORM(TimestampMixin, Base):
    __tablename__ = "api_keys"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: make_id("AK"))
    organization_id: Mapped[str] = mapped_column(ForeignKey("organizations.id"), nullable=False)
    name: Mapped[str] = mapped_column(String, nullable=False)
    key_prefix: Mapped[str] = mapped_column(String(8), nullable=False, index=True)
    key_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    scopes: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    environment: Mapped[str] = mapped_column(String, default="production", nullable=False)
    description: Mapped[str | None] = mapped_column(String, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime)
    # Mandatory (doc 12): authentication rejects keys at/after this UTC instant.
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_by_user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"))
    # Rotation: the old key stays valid until ``rotation_deadline`` (production:
    # min(rotation + 24 h, expires_at); test: the rotation instant).
    rotation_deadline: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    replaced_by_key_id: Mapped[str | None] = mapped_column(ForeignKey("api_keys.id"), nullable=True)
    rotated_from_key_id: Mapped[str | None] = mapped_column(ForeignKey("api_keys.id"), nullable=True)

    organization: Mapped["OrganizationORM"] = relationship()

    __table_args__ = (
        Index("ix_api_keys_organization_id", "organization_id"),
        Index("ix_api_keys_org_environment", "organization_id", "environment"),
        CheckConstraint("environment IN ('test', 'production')", name="ck_api_keys_environment"),
    )


from app.models.org import OrganizationORM  # noqa: E402
