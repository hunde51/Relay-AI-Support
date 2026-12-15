from datetime import datetime

from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, Index, Integer, String, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin, make_id


class InvitationORM(TimestampMixin, Base):
    __tablename__ = "invitations"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: make_id("INV"))
    organization_id: Mapped[str] = mapped_column(ForeignKey("organizations.id"), nullable=False)
    email: Mapped[str] = mapped_column(String, nullable=False)
    role: Mapped[str] = mapped_column(String, default="viewer", nullable=False, server_default="viewer")
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    invited_by_user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), nullable=False)
    status: Mapped[str] = mapped_column(String, default="pending", nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime)
    # Doc 18 — delivery state of the invitation email.
    email_status: Mapped[str] = mapped_column(String, default="pending_send", nullable=False,
                                              server_default="pending_send")
    email_last_sent_at: Mapped[datetime | None] = mapped_column(DateTime)
    email_send_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False, server_default="0")
    email_last_error_code: Mapped[str | None] = mapped_column(String)
    # Token issued by a resend whose email has not been confirmed yet: it replaces token_hash
    # only when the email was sent, so a failed resend never kills the working link.
    pending_token_hash: Mapped[str | None] = mapped_column(String(64))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime)
    revoked_by_user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"))
    accepted_user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"))
    # Reserved for a platform-side owner invitation: accepting it makes the new user the owner.
    invited_as_owner: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False,
                                                   server_default="false")

    organization: Mapped["OrganizationORM"] = relationship()
    invited_by: Mapped["UserORM"] = relationship(foreign_keys=[invited_by_user_id])

    __table_args__ = (
        # At most ONE pending invitation per (organization, email). Accepted,
        # expired and revoked invitations are history and may repeat.
        Index(
            "uq_invitations_org_email_pending",
            "organization_id",
            "email",
            unique=True,
            postgresql_where=text("status = 'pending'"),
            sqlite_where=text("status = 'pending'"),
        ),
        CheckConstraint("role IN ('admin', 'developer', 'viewer')", name="ck_invitations_role"),
        Index("ix_invitations_organization_id", "organization_id"),
        Index("ix_invitations_token_hash", "token_hash"),
        Index("ix_invitations_status", "status"),
        Index("ix_invitations_organization_status", "organization_id", "status"),
        CheckConstraint(
            "email_status IN ('pending_send', 'sent', 'failed', 'not_configured')",
            name="ck_invitations_email_status",
        ),
    )
