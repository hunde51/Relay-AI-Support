from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import field_validator, model_validator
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
    # Hard cap on one sign-in, however often it is refreshed: then sign in again.
    SESSION_MAX_LIFETIME_DAYS: int = 30

    # Failed-login throttling (per normalized email + client IP)
    LOGIN_MAX_FAILED_ATTEMPTS: int = 5
    LOGIN_FAILURE_WINDOW_SECONDS: int = 900
    LOGIN_LOCKOUT_SECONDS: int = 900
    # Failures from one network across every account (password spraying)
    LOGIN_MAX_FAILED_PER_IP: int = 50
    LOGIN_IP_WINDOW_SECONDS: int = 900
    # Failures against one account from every network (distributed guessing)
    LOGIN_MAX_FAILED_PER_ACCOUNT: int = 20
    LOGIN_ACCOUNT_WINDOW_SECONDS: int = 3600
    # Session calls per client IP per window (token refresh, sign-out)
    AUTH_REFRESH_MAX_PER_IP: int = 120
    AUTH_LOGOUT_MAX_PER_IP: int = 60
    AUTH_SESSION_WINDOW_SECONDS: int = 60

    # Signup throttling (per client IP): attempts that pass input validation
    SIGNUP_MAX_ATTEMPTS_PER_IP: int = 5
    SIGNUP_WINDOW_SECONDS: int = 3600
    SIGNUP_LOCKOUT_SECONDS: int = 3600
    # "Forgot password" requests: per address (silently not sent beyond it) and per IP (429)
    PASSWORD_RESET_MAX_PER_EMAIL: int = 3
    PASSWORD_RESET_MAX_PER_IP: int = 10
    PASSWORD_RESET_WINDOW_SECONDS: int = 3600
    # Resending the email-verification code (per user)
    VERIFY_EMAIL_RESEND_MAX: int = 5
    VERIFY_EMAIL_RESEND_WINDOW_SECONDS: int = 3600

    # API keys (customer backends, /v1). Lifetimes are fixed by policy in
    # app/services/api_key_service.py; caps and per-key rate limits are
    # configurable so plans can raise them later.
    API_KEY_MAX_ACTIVE_TEST: int = 10
    API_KEY_MAX_ACTIVE_PRODUCTION: int = 10
    API_KEY_RATE_LIMIT_TEST_PER_MINUTE: int = 30
    API_KEY_RATE_LIMIT_PRODUCTION_PER_MINUTE: int = 300
    API_KEY_ROTATION_GRACE_HOURS: int = 24

    # Transactional email. Resend (HTTP API) wins when RESEND_API_KEY is set,
    # then SMTP when SMTP_HOST is set; otherwise emails are only logged.
    RESEND_API_KEY: str = ""
    # Gate production API keys and invitations on a verified email. None = on
    # in production or whenever an email provider is configured (so local dev
    # without email is never stuck); True/False forces it.
    EMAIL_VERIFICATION_REQUIRED: bool | None = None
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
    # Doc 20: one-time bootstrap secret (>= 32 characters). Empty = POST /bootstrap answers 404.
    # Production refuses to start while it is set (remove it after first use).
    PLATFORM_ADMIN_BOOTSTRAP: str = ""
    # Doc 20: TOTP MFA for platform admins. None = required only when ENVIRONMENT=production.
    PLATFORM_ADMIN_MFA_REQUIRED: bool | None = None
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
    # Per request to a Qdrant server (doc 26); without it the library default applies.
    QDRANT_TIMEOUT_SECONDS: int = 10

    # Knowledge base / RAG (doc 21). D1: embedding model and the shape of its vectors.
    EMBEDDING_PROVIDER: str = "google-genai"
    EMBEDDING_MODEL: str = "gemini-embedding-001"
    EMBEDDING_DIMENSIONS: int = 768
    EMBEDDING_BATCH_SIZE: int = 64
    EMBEDDING_REQUEST_TIMEOUT_SECONDS: float = 60.0
    # Knowledge search (API, portal, AI): one query embedding. A slow provider call is abandoned
    # after this many seconds and tried again, instead of holding the request for a minute.
    QUERY_EMBEDDING_TIMEOUT_SECONDS: float = 5.0
    QUERY_EMBEDDING_ATTEMPTS: int = 2
    QUERY_EMBEDDING_CACHE_SIZE: int = 256
    # D7: chunking, in characters of normalized text.
    KNOWLEDGE_CHUNK_SIZE: int = 800
    KNOWLEDGE_CHUNK_OVERLAP: int = 120
    # D6: calibrated 2026-12-16 against gemini-embedding-001@768 (doc 21 §10): relevant and
    # paraphrased questions scored >= 0.6398, irrelevant ones <= 0.6278. Re-run the live
    # calibration (tests/test_rag_live.py) whenever the embedding model changes.
    KNOWLEDGE_SCORE_THRESHOLD: float = 0.63
    # Evidence at or above this top score is "sufficient", between the threshold and this value
    # "weak" (a reply may be proposed, but a person must approve it). Calibrated 2026-12-19 (doc 31
    # §5): the highest score of a question the documents do NOT answer was 0.716. It is strict on
    # purpose, because only "sufficient" evidence can ever be answered automatically. Re-run the
    # live evaluation (tests/eval) when the embedding model or the LLM changes.
    KNOWLEDGE_STRONG_SCORE: float = 0.72
    KNOWLEDGE_CONTEXT_MAX_CHARS: int = 6000
    KNOWLEDGE_MAX_PDF_PAGES: int = 500
    # D4: DOCX archive limits (checked at upload, stage 4).
    KNOWLEDGE_DOCX_MAX_ENTRIES: int = 1000
    KNOWLEDGE_DOCX_MAX_UNCOMPRESSED_BYTES: int = 50 * 1024 * 1024
    KNOWLEDGE_DOCX_MAX_COMPRESSION_RATIO: float = 100.0
    # D8: answer model; pin a specific model through the environment if needed.
    LLM_MODEL: str = "gemini-flash-latest"
    # Per request; without it a stalled Gemini call hangs an AI run forever (doc 21).
    LLM_REQUEST_TIMEOUT_SECONDS: float = 60.0
    # AI run lifecycle (doc 24, LangGraph P2; D13, D16). A run is claimed with a lease that
    # outlives the worker's hard time limit; an expired lease means the worker died.
    AI_RUN_SOFT_TIME_LIMIT_SECONDS: int = 300
    AI_RUN_TIME_LIMIT_SECONDS: int = 330
    AI_RUN_LEASE_SECONDS: int = 360
    AI_RUN_MAX_ATTEMPTS: int = 3
    # Automatic (non-manual) runs per ticket per rolling hour; more are skipped with an event.
    AI_MAX_AUTO_RUNS_PER_TICKET_PER_HOUR: int = 6
    # Automatic runs on test tickets (test API keys) per organization per rolling day. Test tickets
    # use no monthly quota, so this is their only limit (doc 33). 0 = none.
    AI_MAX_TEST_AUTO_RUNS_PER_ORG_PER_DAY: int = 50
    # Runs of one organization running at the same time; extra claims wait and retry.
    AI_MAX_CONCURRENT_RUNS_PER_ORG: int = 3
    # Automatic runs still queued after this long are skipped (no stale answers).
    AI_MAX_QUEUE_AGE_SECONDS: int = 900
    # A queued run not picked up after this long is sent to the broker again.
    AI_DISPATCH_AFTER_SECONDS: int = 120
    # Automatic execution of AI proposals (D9, doc 32). Platform kill switch: while it is off nothing
    # runs on its own, whatever the organizations chose. Turning it off also stops queued ones.
    # On by default since 2026-12-25 (owner decision): answers at ≥ 70 % confidence go out on their own.
    AI_AUTO_EXECUTION_ENABLED: bool = True
    # Automatic messages to customers (replies and clarifying questions). Owner sign-off given on
    # 2026-12-25; set to false to make every message to a customer wait for a person again.
    AI_CUSTOMER_REPLY_AUTOMATION_SIGNED_OFF: bool = True
    AI_MAX_AUTO_ACTIONS_PER_TICKET_PER_DAY: int = 3
    # The LLM grounding check before an automatic customer-visible action (doc 32). It only costs a
    # call when a message could be sent without a person; without it no such message is sent.
    AI_GROUNDING_CHECK: bool = True
    # The step journal of AI runs (``ai_steps``) is deleted after this many days; 0 = kept forever
    # (doc 34 §5). Runs, proposals and usage are not touched.
    AI_STEP_RETENTION_DAYS: int = 90
    # LangSmith tracing sends prompts (customer text) to a third party. Production refuses to start
    # with its environment variables set unless this is true (D14).
    AI_ALLOW_EXTERNAL_TRACING: bool = False
    REQUEST_LOG_RETENTION_DAYS: int = 90

    # Email integration
    EMAIL_ENCRYPTION_KEY: str = ""
    GMAIL_CLIENT_ID: str = ""
    GMAIL_CLIENT_SECRET: str = ""
    GMAIL_REDIRECT_URI: str = "http://localhost:8000/settings/email/gmail/callback"
    OUTLOOK_CLIENT_ID: str = ""
    OUTLOOK_CLIENT_SECRET: str = ""
    OUTLOOK_REDIRECT_URI: str = "http://localhost:8000/settings/email/outlook/callback"

    # Billing (doc 19): "manual" (default) = plans are access tiers assigned by the platform
    # admin, Stripe disabled; "stripe" = Stripe Checkout/Customer Portal, requires the three
    # STRIPE_* settings below (checked at startup).
    BILLING_MODE: str = "manual"
    STRIPE_SECRET_KEY: str = ""
    STRIPE_WEBHOOK_SECRET: str = ""
    STRIPE_PRICE_TO_PLAN: str = ""  # comma-separated: price_id:plan,price_id2:plan2
    # Shown in manual mode ("contact us"); empty → the public /contact page.
    BILLING_CONTACT_EMAIL: str = ""
    # Platform-only alert: an organization's AI cost per calendar month (USD), once per period.
    AI_COST_ALERT_USD: float = 50.0
    # Worker processes per instance: the in-process rate-limit fallback divides limits by it.
    WEB_CONCURRENCY: int = 1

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
        "SESSION_MAX_LIFETIME_DAYS",
        "LOGIN_MAX_FAILED_PER_IP",
        "LOGIN_IP_WINDOW_SECONDS",
        "LOGIN_MAX_FAILED_PER_ACCOUNT",
        "LOGIN_ACCOUNT_WINDOW_SECONDS",
        "AUTH_REFRESH_MAX_PER_IP",
        "AUTH_LOGOUT_MAX_PER_IP",
        "AUTH_SESSION_WINDOW_SECONDS",
        "SIGNUP_MAX_ATTEMPTS_PER_IP",
        "SIGNUP_WINDOW_SECONDS",
        "SIGNUP_LOCKOUT_SECONDS",
        "PASSWORD_RESET_MAX_PER_EMAIL",
        "PASSWORD_RESET_MAX_PER_IP",
        "PASSWORD_RESET_WINDOW_SECONDS",
        "VERIFY_EMAIL_RESEND_MAX",
        "VERIFY_EMAIL_RESEND_WINDOW_SECONDS",
        "API_KEY_MAX_ACTIVE_TEST",
        "API_KEY_MAX_ACTIVE_PRODUCTION",
        "API_KEY_RATE_LIMIT_TEST_PER_MINUTE",
        "API_KEY_RATE_LIMIT_PRODUCTION_PER_MINUTE",
    )
    def must_be_positive(cls, v: int):
        if v < 1:
            raise ValueError("must be a positive integer")
        return v

    @field_validator("BILLING_MODE")
    def billing_mode_known(cls, v: str):
        v = (v or "manual").strip().lower()
        if v not in ("manual", "stripe"):
            raise ValueError("BILLING_MODE must be 'manual' or 'stripe'")
        return v

    @field_validator("WEB_CONCURRENCY")
    def workers_positive(cls, v: int):
        return max(1, v)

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


    @field_validator("EMBEDDING_PROVIDER")
    @classmethod
    def validate_embedding_provider(cls, v: str) -> str:
        if v != "google-genai":
            raise ValueError("EMBEDDING_PROVIDER must be 'google-genai'")
        return v

    @field_validator("EMBEDDING_MODEL", "LLM_MODEL")
    @classmethod
    def validate_model_name(cls, v: str) -> str:
        v = (v or "").strip()
        if not v or len(v) > 200:
            raise ValueError("model name must be 1-200 characters")
        return v

    @field_validator("EMBEDDING_DIMENSIONS")
    @classmethod
    def validate_embedding_dimensions(cls, v: int) -> int:
        if v not in (768, 1536, 3072):
            raise ValueError("EMBEDDING_DIMENSIONS must be 768, 1536 or 3072")
        return v

    @field_validator("EMBEDDING_BATCH_SIZE")
    @classmethod
    def validate_embedding_batch_size(cls, v: int) -> int:
        if not 1 <= v <= 100:
            raise ValueError("EMBEDDING_BATCH_SIZE must be between 1 and 100")
        return v

    @field_validator("QUERY_EMBEDDING_TIMEOUT_SECONDS")
    @classmethod
    def validate_query_embedding_timeout(cls, v: float) -> float:
        if not 0.5 <= v <= 120:
            raise ValueError("QUERY_EMBEDDING_TIMEOUT_SECONDS must be between 0.5 and 120")
        return v

    @field_validator("QUERY_EMBEDDING_ATTEMPTS")
    @classmethod
    def validate_query_embedding_attempts(cls, v: int) -> int:
        if not 1 <= v <= 5:
            raise ValueError("QUERY_EMBEDDING_ATTEMPTS must be between 1 and 5")
        return v

    @field_validator("EMBEDDING_REQUEST_TIMEOUT_SECONDS")
    @classmethod
    def validate_embedding_timeout(cls, v: float) -> float:
        if not 1 <= v <= 600:
            raise ValueError("EMBEDDING_REQUEST_TIMEOUT_SECONDS must be between 1 and 600")
        return v

    @field_validator("LLM_REQUEST_TIMEOUT_SECONDS")
    @classmethod
    def validate_llm_timeout(cls, v: float) -> float:
        if not 1 <= v <= 600:
            raise ValueError("LLM_REQUEST_TIMEOUT_SECONDS must be between 1 and 600")
        return v

    @field_validator("KNOWLEDGE_CHUNK_SIZE")
    @classmethod
    def validate_chunk_size(cls, v: int) -> int:
        if not 100 <= v <= 4000:
            raise ValueError("KNOWLEDGE_CHUNK_SIZE must be between 100 and 4000")
        return v

    @field_validator("KNOWLEDGE_CHUNK_OVERLAP")
    @classmethod
    def validate_chunk_overlap(cls, v: int) -> int:
        if v < 0:
            raise ValueError("KNOWLEDGE_CHUNK_OVERLAP must be >= 0")
        return v

    @model_validator(mode="after")
    def validate_chunk_overlap_vs_size(self):
        if self.KNOWLEDGE_CHUNK_OVERLAP * 2 >= self.KNOWLEDGE_CHUNK_SIZE:
            raise ValueError("KNOWLEDGE_CHUNK_OVERLAP must be less than half of KNOWLEDGE_CHUNK_SIZE")
        return self

    @field_validator("KNOWLEDGE_SCORE_THRESHOLD")
    @classmethod
    def validate_score_threshold(cls, v: float) -> float:
        if not 0 <= v < 1:
            raise ValueError("KNOWLEDGE_SCORE_THRESHOLD must be in [0, 1)")
        return v

    @field_validator("KNOWLEDGE_CONTEXT_MAX_CHARS")
    @classmethod
    def validate_context_max_chars(cls, v: int) -> int:
        if v < 1000:
            raise ValueError("KNOWLEDGE_CONTEXT_MAX_CHARS must be at least 1000")
        return v

    @field_validator("KNOWLEDGE_MAX_PDF_PAGES", "KNOWLEDGE_DOCX_MAX_ENTRIES", "KNOWLEDGE_DOCX_MAX_UNCOMPRESSED_BYTES")
    @classmethod
    def validate_positive_limit(cls, v: int) -> int:
        if v < 1:
            raise ValueError("knowledge limits must be at least 1")
        return v

    @field_validator("KNOWLEDGE_DOCX_MAX_COMPRESSION_RATIO")
    @classmethod
    def validate_compression_ratio(cls, v: float) -> float:
        if v < 1:
            raise ValueError("KNOWLEDGE_DOCX_MAX_COMPRESSION_RATIO must be at least 1")
        return v


TRACING_VARIABLES = ("LANGSMITH_TRACING", "LANGSMITH_TRACING_V2", "LANGCHAIN_TRACING", "LANGCHAIN_TRACING_V2")


def assert_no_external_tracing(config) -> None:
    """D14: called when the API and the Celery workers start."""
    active = [n for n in TRACING_VARIABLES if os.environ.get(n, "").strip().lower() in ("1", "true", "yes", "on")]
    if active and config.ENVIRONMENT.lower() == "production" and not getattr(config, "AI_ALLOW_EXTERNAL_TRACING", False):
        raise RuntimeError(
            f"{', '.join(active)} would send customer text to LangSmith. Unset it, or set "
            "AI_ALLOW_EXTERNAL_TRACING=true if that was approved."
        )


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
        SESSION_MAX_LIFETIME_DAYS = 30
        LOGIN_MAX_FAILED_PER_IP = 50
        LOGIN_IP_WINDOW_SECONDS = 900
        LOGIN_MAX_FAILED_PER_ACCOUNT = 20
        LOGIN_ACCOUNT_WINDOW_SECONDS = 3600
        AUTH_REFRESH_MAX_PER_IP = 120
        AUTH_LOGOUT_MAX_PER_IP = 60
        AUTH_SESSION_WINDOW_SECONDS = 60
        SIGNUP_MAX_ATTEMPTS_PER_IP = 5
        SIGNUP_WINDOW_SECONDS = 3600
        SIGNUP_LOCKOUT_SECONDS = 3600
        PASSWORD_RESET_MAX_PER_EMAIL = 3
        PASSWORD_RESET_MAX_PER_IP = 10
        PASSWORD_RESET_WINDOW_SECONDS = 3600
        VERIFY_EMAIL_RESEND_MAX = 5
        VERIFY_EMAIL_RESEND_WINDOW_SECONDS = 3600
        API_KEY_MAX_ACTIVE_TEST = 10
        API_KEY_MAX_ACTIVE_PRODUCTION = 10
        API_KEY_RATE_LIMIT_TEST_PER_MINUTE = 30
        API_KEY_RATE_LIMIT_PRODUCTION_PER_MINUTE = 300
        API_KEY_ROTATION_GRACE_HOURS = 24
        RESEND_API_KEY = ""
        EMAIL_VERIFICATION_REQUIRED = None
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
        PLATFORM_ADMIN_MFA_REQUIRED = None
        PLATFORM_ADMIN_EMAIL = ""
        PLATFORM_ADMIN_NAME = "Platform Admin"
        PLATFORM_ADMIN_PASSWORD = ""
        STORAGE_BACKEND = "local"
        UPLOAD_DIR = "uploads"
        MAX_UPLOAD_BYTES = 10 * 1024 * 1024
        QDRANT_URL = None
        QDRANT_API_KEY = None
        QDRANT_PATH = ".qdrant"
        EMBEDDING_PROVIDER = "google-genai"
        EMBEDDING_MODEL = "gemini-embedding-001"
        EMBEDDING_DIMENSIONS = 768
        EMBEDDING_BATCH_SIZE = 64
        EMBEDDING_REQUEST_TIMEOUT_SECONDS = 60.0
        KNOWLEDGE_CHUNK_SIZE = 800
        KNOWLEDGE_CHUNK_OVERLAP = 120
        KNOWLEDGE_SCORE_THRESHOLD = 0.63
        KNOWLEDGE_CONTEXT_MAX_CHARS = 6000
        KNOWLEDGE_MAX_PDF_PAGES = 500
        KNOWLEDGE_DOCX_MAX_ENTRIES = 1000
        KNOWLEDGE_DOCX_MAX_UNCOMPRESSED_BYTES = 50 * 1024 * 1024
        KNOWLEDGE_DOCX_MAX_COMPRESSION_RATIO = 100.0
        LLM_MODEL = "gemini-flash-latest"
        LLM_REQUEST_TIMEOUT_SECONDS = 60.0
        REQUEST_LOG_RETENTION_DAYS = 90
        EMAIL_ENCRYPTION_KEY = ""
        GMAIL_CLIENT_ID = ""
        GMAIL_CLIENT_SECRET = ""
        GMAIL_REDIRECT_URI = ""
        OUTLOOK_CLIENT_ID = ""
        OUTLOOK_CLIENT_SECRET = ""
        OUTLOOK_REDIRECT_URI = ""
        BILLING_MODE = "manual"
        STRIPE_SECRET_KEY = ""
        STRIPE_WEBHOOK_SECRET = ""
        STRIPE_PRICE_TO_PLAN = ""
        BILLING_CONTACT_EMAIL = ""
        AI_COST_ALERT_USD = 50.0
        WEB_CONCURRENCY = 1
    settings = DummySettings() # type: ignore
