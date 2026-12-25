from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi.responses import HTMLResponse

from app.api.agent import router as agent_router
from app.api.ai import router as ai_router
from app.api.analytics import router as analytics_router
from app.api.api_keys import router as api_keys_router
from app.api.auth import router as auth_router
from app.api.customers import router as customers_router
from app.api.dashboard import router as dashboard_router
from app.api.external import router as external_router
from app.api.knowledge import router as knowledge_router
from app.api.notifications import router as notifications_router
from app.api.settings import router as settings_router
from app.api.tickets import router as tickets_router
from app.api.webhooks import router as webhooks_router
from app.api.websockets import router as ws_router
from app.api.email_integration import router as email_router
from app.api.widget import router as widget_router
from app.api.invitations import router as invitations_router
from app.api.members import router as members_router
from app.api.organizations import router as organizations_router
from app.api.usage import router as usage_router
from app.api.stripe_webhook import router as stripe_router
from app.api.billing import router as billing_router
from app.api.platform_admin import router as platform_admin_router
from app.core.middleware import AuthMiddleware, StructuredLogMiddleware, RateLimitMiddleware, UsageTrackingMiddleware
from app.core.metrics import request_duration
from app.core.config import settings
from app.core.logging_config import configure_logging
from app.db.seed import run as run_seed
import time
import logging

# Configure structured JSON logging before anything else logs
configure_logging()
logger = logging.getLogger("app.startup")

_DEV_SECRETS = {
    "dev-only-jwt-secret-change-me-32chars",
    "dev-only-platform-admin-secret-32ch",
}


def _assert_production_secrets() -> None:
    """Fail fast if production is started with known development placeholder secrets."""
    from app.core.config import settings
    env = settings.ENVIRONMENT.lower()
    if env not in ("production", "staging"):
        return
    if settings.JWT_SECRET in _DEV_SECRETS:
        raise RuntimeError(
            "JWT_SECRET is set to a development placeholder. "
            "Generate a real secret before deploying to production."
        )
    if settings.PLATFORM_ADMIN_SECRET in _DEV_SECRETS:
        raise RuntimeError(
            "PLATFORM_ADMIN_SECRET is set to a development placeholder. "
            "Generate a real secret before deploying to production."
        )
    if env == "production" and (getattr(settings, "PLATFORM_ADMIN_BOOTSTRAP", "") or "").strip():
        # Doc 20: the first superadmin is created with `python -m app.cli platform-admin create`
        # (or bootstrap in a non-production environment); the bootstrap secret must be unset.
        raise RuntimeError(
            "PLATFORM_ADMIN_BOOTSTRAP must be empty in production. Create platform admins with "
            "`python -m app.cli platform-admin create`."
        )
    if not settings.QDRANT_URL:
        raise RuntimeError(
            "QDRANT_URL must be set in production. "
            "The local .qdrant file path fallback is not available in production."
        )
    if not settings.REDIS_URL:
        # Doc 19: the API and login rate limiters must be shared across workers and instances.
        raise RuntimeError(
            "REDIS_URL must be set in production. Without it the API and login rate limiters "
            "run per process and the plan limits are not enforced across workers."
        )
    logger.info("startup_checks=passed environment=%s", env)


def _assert_billing_config() -> None:
    """Doc 19: BILLING_MODE=stripe needs STRIPE_SECRET_KEY, STRIPE_WEBHOOK_SECRET and a price map
    onto assignable plans; refuse to start otherwise."""
    from app.core.billing_policy import check_billing_config
    from app.core.config import settings

    check_billing_config(settings)


def _assert_environment_explicit() -> None:
    """Production containers must set ENVIRONMENT explicitly.

    ENVIRONMENT silently defaulting to 'development' would keep the dev
    token endpoint (/auth/token) reachable in production. Fail the boot
    instead.
    """
    import os
    from app.core.config import settings

    env = settings.ENVIRONMENT.lower()
    if env in ("production", "staging"):
        # Explicit and safe — production paths are gated.
        return
    # Non-production: allowed, but the raw env var must be present when the
    # process looks like a containerised deployment (docker-compose sets it).
    if not os.environ.get("ENVIRONMENT") and os.environ.get("DOCKER_CONTAINER"):
        raise RuntimeError(
            "ENVIRONMENT must be set explicitly (production|staging|development|test). "
            "A silent 'development' default in production keeps dev auth shortcuts reachable."
        )


@asynccontextmanager
async def lifespan(app: FastAPI):
    _assert_environment_explicit()
    _assert_production_secrets()
    _assert_billing_config()
    from app.core.config import assert_no_external_tracing, settings

    assert_no_external_tracing(settings)
    logger.info("startup event=lifespan_start")
    # Run idempotent seed on every startup (safe — skips if already seeded)
    await run_seed()
    yield
    logger.info("startup event=lifespan_shutdown")


app = FastAPI(
    title="RelayAI Support API",
    lifespan=lifespan,
    swagger_ui_parameters={"persistAuthorization": True},
)


def _custom_openapi():
    if app.openapi_schema:
        return app.openapi_schema
    from fastapi.openapi.utils import get_openapi
    schema = get_openapi(
        title=app.title,
        version="1.0.0",
        routes=app.routes,
    )
    # Add Bearer security scheme so Swagger shows the Authorize button
    schema.setdefault("components", {})
    schema["components"]["securitySchemes"] = {
        "BearerAuth": {
            "type": "http",
            "scheme": "bearer",
            "bearerFormat": "JWT",
            "description": (
                "Paste your JWT token without the 'Bearer' prefix. "
                "Get a platform-admin token from POST /platform-admin/api/auth/login. "
                "Get a portal token from POST /auth/login."
            ),
        }
    }
    # Public endpoints — no auth required, no lock in Swagger
    public_paths = {
        "/", "/health", "/metrics", "/widget.js",
        "/auth/login", "/auth/token", "/auth/forgot-password",
        "/auth/reset-password", "/auth/reset-password/validate",
        "/organizations", "/auth/signup/verify", "/auth/signup/resend",
        "/platform-admin/api/auth/login",
        "/platform-admin/api/bootstrap",
        "/invitations/validate/{token}", "/invitations/accept",
    }
    for path, ops in schema.get("paths", {}).items():
        for operation in ops.values():
            if path not in public_paths:
                operation.setdefault("security", [{"BearerAuth": []}])
    app.openapi_schema = schema
    return schema


app.openapi = _custom_openapi  # type: ignore

@app.get("/")
def root():
    return {
        "message": "RelayAI Support API is running",
        "docs": "/docs",
        "health": "/health"
    }

# Starlette executes add_middleware in LIFO order (last registered runs first).
# Execution order: CORSMiddleware -> AuthMiddleware -> StructuredLogMiddleware
# -> RateLimitMiddleware -> UsageTrackingMiddleware -> routes.
app.add_middleware(UsageTrackingMiddleware)
app.add_middleware(RateLimitMiddleware, max_requests=200, window_seconds=60)
app.add_middleware(StructuredLogMiddleware)
app.add_middleware(AuthMiddleware)


@app.middleware("http")
async def _prometheus_duration(request: Request, call_next):
    start = time.monotonic()
    response = await call_next(request)
    request_duration.observe(time.monotonic() - start)
    return response

_IS_PRODUCTION = (getattr(settings, "ENVIRONMENT", "development") or "").lower() in ("production", "prod")
app.add_middleware(
    CORSMiddleware,
    # Production: the configured FRONTEND_URL only. Elsewhere also any local
    # dev port on localhost or 127.0.0.1 (Vite, preview servers, Docker).
    allow_origins=[settings.FRONTEND_URL.rstrip("/")] + (
        [] if _IS_PRODUCTION else ["http://localhost:5173", "http://localhost:3000"]
    ),
    allow_origin_regex=None if _IS_PRODUCTION else r"http://(localhost|127\.0\.0\.1)(:\d+)?",
    allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "X-API-Key", "X-Request-Id", "X-Platform-Reauth",
                   "Idempotency-Key"],
    # Readable by the portal's API console (/v1 responses); browsers hide other headers.
    expose_headers=["X-Request-Id", "X-RateLimit-Limit", "X-RateLimit-Remaining", "X-RateLimit-Scope",
                    "Retry-After", "Idempotent-Replay"],
    allow_credentials=False,
)

# ── Ticket business-rule errors (doc 14) ──────────────────────────────────────
from fastapi.exceptions import RequestValidationError  # noqa: E402
from fastapi.encoders import jsonable_encoder  # noqa: E402
from fastapi.exception_handlers import request_validation_exception_handler  # noqa: E402
from fastapi.responses import JSONResponse  # noqa: E402

from app.core.ticket_policy import TicketRuleError  # noqa: E402

_ENVELOPE_PREFIXES = ("/tickets", "/v1/tickets", "/customers", "/v1/customers", "/v1/knowledge", "/usage", "/webhooks",
                      "/members", "/invitations", "/organizations/current", "/settings/plan", "/billing",
                      "/platform-admin")


from fastapi.exception_handlers import http_exception_handler  # noqa: E402
from starlette.exceptions import HTTPException as StarletteHTTPException  # noqa: E402

from app.core.api_errors import is_v1, v1_error_body  # noqa: E402


@app.exception_handler(StarletteHTTPException)
async def _http_error(request: Request, exc: StarletteHTTPException):
    """/v1 errors keep ``detail`` and add the uniform ``error`` object; other routes are unchanged."""
    if not is_v1(request):
        return await http_exception_handler(request, exc)
    headers = getattr(exc, "headers", None)
    return JSONResponse(status_code=exc.status_code, headers=headers,
                        content=jsonable_encoder(v1_error_body(request, exc.status_code, exc.detail, headers)))


@app.exception_handler(TicketRuleError)
async def _ticket_rule_error(request: Request, exc: TicketRuleError):
    detail = exc.detail()
    detail.setdefault("request_id", getattr(request.state, "request_id", None))
    headers = getattr(exc, "headers", None)
    content = v1_error_body(request, exc.status_code, detail, headers) if is_v1(request) else {"detail": detail}
    return JSONResponse(
        status_code=exc.status_code,
        content=jsonable_encoder(content),
        headers=headers,
    )


@app.exception_handler(RequestValidationError)
async def _validation_error(request: Request, exc: RequestValidationError):
    """Ticket and customer routes answer 422 with the standard envelope; other routes keep FastAPI's list."""
    if not request.url.path.startswith(_ENVELOPE_PREFIXES):
        return await request_validation_exception_handler(request, exc)
    errors = exc.errors()
    field_errors: dict[str, str] = {}
    for err in errors:
        # Drop only the leading location ("body", "query", ...): a field may itself be named "body".
        raw = list(err.get("loc", ()))
        loc = [str(p) for p in (raw[1:] if raw and raw[0] in ("body", "query", "path", "header") else raw)]
        field_errors.setdefault(".".join(loc) or "request", err.get("msg", "Invalid value"))
    first = next(iter(field_errors.items()), ("request", "Invalid request"))
    detail = {
        "code": "validation_error",
        "message": f"{first[0]}: {first[1]}",
        "field_errors": field_errors,
        "request_id": getattr(request.state, "request_id", None),
    }
    content = v1_error_body(request, 422, detail) if is_v1(request) else {"detail": detail}
    return JSONResponse(status_code=422, content=jsonable_encoder(content))


app.include_router(tickets_router)
app.include_router(knowledge_router)
app.include_router(customers_router)
app.include_router(analytics_router)
app.include_router(settings_router)
app.include_router(agent_router)
app.include_router(ai_router)
app.include_router(auth_router)
app.include_router(dashboard_router)
app.include_router(notifications_router)
app.include_router(ws_router)
app.include_router(api_keys_router)
app.include_router(external_router)
app.include_router(webhooks_router)
app.include_router(email_router)
app.include_router(widget_router)
app.include_router(invitations_router)
app.include_router(members_router)
app.include_router(organizations_router)
app.include_router(usage_router)
app.include_router(stripe_router)
app.include_router(billing_router)
app.include_router(platform_admin_router)

_WIDGET_JS = (Path(__file__).resolve().parent / "widget_script" / "widget.js").read_text()


@app.get("/widget.js", response_class=HTMLResponse, include_in_schema=False)
async def serve_widget_js():
    return HTMLResponse(_WIDGET_JS, media_type="application/javascript")


@app.get("/health")
def health():
    """Liveness probe — process is alive."""
    return {"status": "ok"}


@app.get("/health/ready")
async def health_ready():
    """Readiness probe — verifies every required dependency is reachable.

    Returns 200 when all checks pass, 503 when any check fails.
    The response body lists the status of each dependency so operators
    can tell at a glance which one is down.
    """
    import asyncio
    from fastapi.responses import JSONResponse

    checks: dict[str, str] = {}
    failed = False

    # ── PostgreSQL ────────────────────────────────────────────────────────────
    try:
        from sqlalchemy import text
        from app.db.database import SessionLocal
        async with SessionLocal() as db:
            await db.execute(text("SELECT 1"))
        checks["postgres"] = "ok"
    except Exception as exc:
        checks["postgres"] = f"error: {exc}"
        failed = True

    # ── Redis ─────────────────────────────────────────────────────────────────
    try:
        from app.core.config import settings
        if settings.REDIS_URL:
            import redis.asyncio as aioredis  # type: ignore
            r = aioredis.from_url(settings.REDIS_URL, socket_connect_timeout=3)
            await r.ping()
            await r.aclose()
            checks["redis"] = "ok"
        else:
            checks["redis"] = "not_configured"
    except Exception as exc:
        checks["redis"] = f"error: {exc}"
        failed = True

    # ── Qdrant ────────────────────────────────────────────────────────────────
    try:
        from app.core.config import settings
        if settings.QDRANT_URL:
            import httpx
            async with httpx.AsyncClient(timeout=5) as client:
                resp = await client.get(f"{settings.QDRANT_URL}/healthz")
            if resp.status_code == 200:
                checks["qdrant"] = "ok"
            else:
                checks["qdrant"] = f"error: HTTP {resp.status_code}"
                failed = True
        else:
            checks["qdrant"] = "local_fallback"
    except Exception as exc:
        checks["qdrant"] = f"error: {exc}"
        failed = True

    # ── Rate limiters (doc 19): serving, but on the per-process fallback ───────
    degraded = False
    try:
        from app.core.api_key_rate_limit import get_api_key_rate_limiter
        from app.core.login_rate_limit import get_login_rate_limiter

        fallback = [name for name, limiter in (("api_key", get_api_key_rate_limiter()),
                                                ("login", get_login_rate_limiter()))
                    if limiter.fallback_active()]
        checks["rate_limiter"] = f"fallback_in_memory: {', '.join(fallback)}" if fallback else "ok"
        degraded = bool(fallback)
    except Exception as exc:
        checks["rate_limiter"] = f"error: {exc}"

    # ── Alembic migration state ───────────────────────────────────────────────
    try:
        from sqlalchemy import text
        from app.db.database import SessionLocal
        async with SessionLocal() as db:
            result = await db.execute(
                text("SELECT version_num FROM alembic_version LIMIT 1")
            )
            row = result.fetchone()
            checks["migrations"] = row[0] if row else "no_migration_run"
    except Exception as exc:
        checks["migrations"] = f"error: {exc}"
        # Migration table missing is a warning, not fatal for the readiness check
        # (the migrate service handles it before backend starts)

    # A limiter fallback keeps serving (200) but is reported as degraded.
    status_code = 503 if failed else 200
    body = {
        "status": "degraded" if (failed or degraded) else "ready",
        "checks": checks,
    }
    return JSONResponse(content=body, status_code=status_code)


@app.get("/metrics")
def metrics():
    try:
        from app.core.metrics import exposition

        body, media_type = exposition()
        return Response(body, media_type=media_type)
    except Exception:
        return {"error": "metrics_unavailable"}
