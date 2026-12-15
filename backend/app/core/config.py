from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import field_validator
import os
import sys


class Settings(BaseSettings):
    DATABASE_URL: str
    # Safe-ish dev fallback so local startup and tests do not crash when the
    # secret is omitted. Override this in any real deployment.
    JWT_SECRET: str = "dev-only-jwt-secret-change-me-32chars"
    GEMINI_API_KEY: str | None = None
    REDIS_URL: str | None = None

    # Portal session lifetimes
    ACCESS_TOKEN_TTL_MINUTES: int = 15
    REFRESH_TOKEN_TTL_DAYS: int = 7

    # Failed-login throttling (per normalized email + client IP)
    LOGIN_MAX_FAILED_ATTEMPTS: int = 5
    LOGIN_FAILURE_WINDOW_SECONDS: int = 900
    LOGIN_LOCKOUT_SECONDS: int = 900

    # API keys (customer backends, /v1). Lifetimes are fixed by policy in
    # app/services/api_key_service.py; caps and per-key rate limits are
    # configurable so plans can raise them later.
    API_KEY_MAX_ACTIVE_TEST: int = 10
    API_KEY_MAX_ACTIVE_PRODUCTION: int = 10
    API_KEY_RATE_LIMIT_TEST_PER_MINUTE: int = 30
    API_KEY_RATE_LIMIT_PRODUCTION_PER_MINUTE: int = 300
    API_KEY_ROTATION_GRACE_HOURS: int = 24

    # SMTP settings (for transactional emails)
    SMTP_HOST: str = ""
    SMTP_PORT: int = 587
    SMTP_USER: str = ""
    SMTP_PASSWORD: str = ""
    EMAIL_FROM: str = "noreply@relayai.io"
    APP_BASE_URL: str = "http://localhost:8000"
    FRONTEND_URL: str = "http://localhost:5173"
    ENVIRONMENT: str = "development"
    # Webhooks (doc 17): http only in development with this flag; private targets never in production.
    WEBHOOK_ALLOW_INSECURE: bool = False
    WEBHOOK_ALLOW_PRIVATE_TARGETS: bool = False

    # Platform admin
    PLATFORM_ADMIN_SECRET: str = "dev-only-platform-admin-secret-32ch"
    # Comma-separated bootstrap admin: "email:name:password" (dev/init only)
    PLATFORM_ADMIN_BOOTSTRAP: str = ""
    # Seed credentials — read only by seed.py, never used at request time
    PLATFORM_ADMIN_EMAIL: str = ""
    PLATFORM_ADMIN_NAME: str = "Platform Admin"
    PLATFORM_ADMIN_PASSWORD: str = ""
    STORAGE_BACKEND: str = "local"
    UPLOAD_DIR: str = "uploads"
    MAX_UPLOAD_BYTES: int = 10 * 1024 * 1024
    QDRANT_URL: str | None = None
    QDRANT_API_KEY: str | None = None
    QDRANT_PATH: str = ".qdrant"
    REQUEST_LOG_RETENTION_DAYS: int = 90

    # Email integration
    EMAIL_ENCRYPTION_KEY: str = ""
    GMAIL_CLIENT_ID: str = ""
    GMAIL_CLIENT_SECRET: str = ""
    GMAIL_REDIRECT_URI: str = "http://localhost:8000/settings/email/gmail/callback"
    OUTLOOK_CLIENT_ID: str = ""
    OUTLOOK_CLIENT_SECRET: str = ""
    OUTLOOK_REDIRECT_URI: str = "http://localhost:8000/settings/email/outlook/callback"

    # Stripe (optional)
    STRIPE_WEBHOOK_SECRET: str = ""
    STRIPE_PRICE_TO_PLAN: str = ""  # comma-separated: price_id:plan,price_id2:plan2

    model_config = SettingsConfigDict(
        # Allow tests to suppress .env file loading by setting ENV_FILE=none
        env_file=None if os.environ.get("ENV_FILE") == "none" else ".env",
        extra="ignore",
    )

    @field_validator("JWT_SECRET")
    def jwt_must_be_strong(cls, v: str):
        if not v or len(v) < 32:
            raise ValueError("JWT_SECRET must be at least 32 characters")
        return v

    @field_validator("ACCESS_TOKEN_TTL_MINUTES")
    def access_ttl_must_be_short(cls, v: int):
        if not 1 <= v <= 30:
            raise ValueError("ACCESS_TOKEN_TTL_MINUTES must be between 1 and 30")
        return v

    @field_validator(
        "REFRESH_TOKEN_TTL_DAYS",
        "LOGIN_MAX_FAILED_ATTEMPTS",
        "LOGIN_FAILURE_WINDOW_SECONDS",
        "LOGIN_LOCKOUT_SECONDS",
        "API_KEY_MAX_ACTIVE_TEST",
        "API_KEY_MAX_ACTIVE_PRODUCTION",
        "API_KEY_RATE_LIMIT_TEST_PER_MINUTE",
        "API_KEY_RATE_LIMIT_PRODUCTION_PER_MINUTE",
    )
    def must_be_positive(cls, v: int):
        if v < 1:
            raise ValueError("must be a positive integer")
        return v

    @field_validator("API_KEY_ROTATION_GRACE_HOURS")
    def rotation_grace_bounded(cls, v: int):
        if not 0 <= v <= 24:
            raise ValueError("API_KEY_ROTATION_GRACE_HOURS must be between 0 and 24")
        return v

    @field_validator("DATABASE_URL")
    def db_url_must_be_valid(cls, v: str):
        if not v.startswith(("postgresql", "sqlite", "mysql")):
            raise ValueError("DATABASE_URL must be a valid DB url (postgresql|sqlite|mysql)")
        return v


def require_gemini_api_key() -> str:
    if not settings.GEMINI_API_KEY:
        raise RuntimeError("GEMINI_API_KEY is required for AI and knowledge-base operations")
    return settings.GEMINI_API_KEY


try:
    settings = Settings()
except Exception as e:
    # During inspection or build, environment variables might be missing.
    # Log the error but don't exit, allowing the app instance to be inspected if possible.
    print(f"Configuration warning: {e}")
    # Provide a dummy settings object for inspection time
    class DummySettings:
        DATABASE_URL = "sqlite+aiosqlite:///:memory:"
        JWT_SECRET = "dev-only-jwt-secret-change-me-32chars"
        GEMINI_API_KEY = None
        REDIS_URL = None
        ACCESS_TOKEN_TTL_MINUTES = 15
        REFRESH_TOKEN_TTL_DAYS = 7
        LOGIN_MAX_FAILED_ATTEMPTS = 5
        LOGIN_FAILURE_WINDOW_SECONDS = 900
        LOGIN_LOCKOUT_SECONDS = 900
        API_KEY_MAX_ACTIVE_TEST = 10
        API_KEY_MAX_ACTIVE_PRODUCTION = 10
        API_KEY_RATE_LIMIT_TEST_PER_MINUTE = 30
        API_KEY_RATE_LIMIT_PRODUCTION_PER_MINUTE = 300
        API_KEY_ROTATION_GRACE_HOURS = 24
        SMTP_HOST = ""
        SMTP_PORT = 587
        SMTP_USER = ""
        SMTP_PASSWORD = ""
        EMAIL_FROM = "noreply@relayai.io"
        APP_BASE_URL = "http://localhost:8000"
        FRONTEND_URL = "http://localhost:5173"
        ENVIRONMENT = "development"
        WEBHOOK_ALLOW_INSECURE = False
        WEBHOOK_ALLOW_PRIVATE_TARGETS = False
        PLATFORM_ADMIN_SECRET = "dev-only-platform-admin-secret-32ch"
        PLATFORM_ADMIN_BOOTSTRAP = ""
        PLATFORM_ADMIN_EMAIL = ""
        PLATFORM_ADMIN_NAME = "Platform Admin"
        PLATFORM_ADMIN_PASSWORD = ""
        STORAGE_BACKEND = "local"
        UPLOAD_DIR = "uploads"
        MAX_UPLOAD_BYTES = 10 * 1024 * 1024
        QDRANT_URL = None
        QDRANT_API_KEY = None
        QDRANT_PATH = ".qdrant"
        REQUEST_LOG_RETENTION_DAYS = 90
        EMAIL_ENCRYPTION_KEY = ""
        GMAIL_CLIENT_ID = ""
        GMAIL_CLIENT_SECRET = ""
        GMAIL_REDIRECT_URI = ""
        OUTLOOK_CLIENT_ID = ""
        OUTLOOK_CLIENT_SECRET = ""
        OUTLOOK_REDIRECT_URI = ""
        STRIPE_WEBHOOK_SECRET = ""
        STRIPE_PRICE_TO_PLAN = ""
    settings = DummySettings() # type: ignore
