from datetime import datetime

from sqlalchemy import DateTime, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, make_id, utc_now


class PendingSignupORM(Base):
    """A self-signup waiting for its email code. No user or organization exists yet.

    Only hashes are stored: the bcrypt password hash, a SHA-256 of the browser's
    signup token and a keyed hash of the 6-digit code. The row is deleted when the
    code is entered (the account is created then) or after it expires.
    """

    __tablename__ = "pending_signups"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: make_id("PSU"))
    # One pending signup per address: starting again replaces it.
    email: Mapped[str] = mapped_column(String, nullable=False, unique=True)
    name: Mapped[str] = mapped_column(String, nullable=False)
    org_name: Mapped[str] = mapped_column(String, nullable=False)
    password_hash: Mapped[str] = mapped_column(String, nullable=False)
    signup_token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    code_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    code_expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now, nullable=False)

    __table_args__ = (Index("ix_pending_signups_expires_at", "expires_at"),)
