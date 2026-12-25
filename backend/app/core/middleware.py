import logging
import time
import uuid
from collections import defaultdict
from typing import Callable, Dict

import jwt
from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

from app.core.api_errors import is_v1, v1_error_body
from app.core import log_context
from app.core.config import settings

EXCLUDED_PATHS = {"/health", "/docs", "/redoc", "/openapi.json", "/metrics"}

logger = logging.getLogger("app.http")

try:
    import aioredis  # type: ignore
    _HAS_AIREDIS = True
except Exception:
    aioredis = None
    _HAS_AIREDIS = False


class AuthMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next: Callable):
        request.state.current_user = None

        auth = request.headers.get("authorization") or request.headers.get("Authorization")
        if auth and auth.lower().startswith("bearer "):
            token = auth.split(" ", 1)[1]
            try:
                payload = jwt.decode(token, settings.JWT_SECRET, algorithms=["HS256"])
                # Only short-lived portal access tokens authenticate requests.
                # ``ver`` is compared to the user row in require_portal_user,
                # which already loads that row — no extra query here.
                if payload.get("typ") == "access":
                    request.state.current_user = {
                        "auth_method": "jwt",
                        "user_id": payload.get("sub"),
                        "organization_id": payload.get("org"),
                        "role": payload.get("role"),
                        "token_version": payload.get("ver"),
                        "session_id": payload.get("sid"),
                    }
            except Exception:
                request.state.current_user = None

        return await call_next(request)



# Paths that carry a secret (doc 18): the deprecated GET /invitations/validate/{token}.
_SECRET_PATH_PREFIXES = ("/invitations/validate/",)


def loggable_path(path: str) -> str:
    """The request path with any secret segment redacted (tokens must never reach logs)."""
    for prefix in _SECRET_PATH_PREFIXES:
        if path.startswith(prefix):
            return prefix + "[redacted]"
    return path


class StructuredLogMiddleware(BaseHTTPMiddleware):
    """Structured request logging with request ID, duration, and auth context."""

    async def dispatch(self, request: Request, call_next: Callable):
        # The full id: api_request_logs.request_id is unique, and 8 characters collide (X-01).
        request_id = uuid.uuid4().hex
        request.state.request_id = request_id
        with log_context.bound(request_id=request_id):
            response = await self._handle(request, call_next, request_id)
        # Every response names its request (errors included), the same id error bodies carry,
        # so a failing call can be matched to the server logs.
        response.headers.setdefault("X-Request-Id", request_id)
        return response

    async def _handle(self, request: Request, call_next: Callable, request_id: str):
        start = time.monotonic()

        try:
            response = await call_next(request)
        except HTTPException as he:
            duration = time.monotonic() - start
            user = getattr(request.state, "current_user", None)
            logger.info(
                "request_id=%s method=%s path=%s status=%d duration=%.3f org=%s user=%s",
                request_id, request.method, loggable_path(request.url.path),
                he.status_code, duration,
                (user or {}).get("organization_id", "-"),
                (user or {}).get("user_id", "-"),
            )
            if is_v1(request):
                return JSONResponse(status_code=he.status_code, content=v1_error_body(request, he.status_code, he.detail))
            return JSONResponse(status_code=he.status_code, content={"error": he.detail})
        except Exception:
            duration = time.monotonic() - start
            user = getattr(request.state, "current_user", None)
            logger.exception(
                "request_id=%s method=%s path=%s status=500 duration=%.3f org=%s user=%s",
                request_id, request.method, loggable_path(request.url.path),
                duration,
                (user or {}).get("organization_id", "-"),
                (user or {}).get("user_id", "-"),
            )
            if is_v1(request):
                return JSONResponse(status_code=500, content=v1_error_body(
                    request, 500, {"code": "internal_error",
                                   "message": "Something went wrong on our side. Retry later; quote request_id to support."}))
            return JSONResponse(status_code=500, content={"error": "internal_server_error"})

        duration = time.monotonic() - start
        user = getattr(request.state, "current_user", None)
        logger.info(
            "request_id=%s method=%s path=%s status=%d duration=%.3f org=%s user=%s",
            request_id, request.method, loggable_path(request.url.path),
            response.status_code, duration,
            (user or {}).get("organization_id", "-"),
            (user or {}).get("user_id", "-"),
        )
        return response


class UsageTrackingMiddleware(BaseHTTPMiddleware):
    """Safety net for the /v1 request ledger (doc 16).

    Every /v1 request authenticated with a valid key gets exactly one ``api_request_logs`` row.
    Route handlers log their own outcome (``external._log_outcome`` sets ``v1_logged``); this
    middleware logs the rest — body-validation 422s, and unhandled exceptions (logged as 500,
    never billable) — then lets the response or exception continue.

    Portal (JWT) requests are NOT API usage and are not counted (they used to be, fire-and-forget).
    Requests with a missing or invalid key have no organization and are left to HTTP metrics.
    """

    async def dispatch(self, request: Request, call_next: Callable):
        if not request.url.path.startswith("/v1/"):
            return await call_next(request)
        try:
            response = await call_next(request)
        except Exception:
            await self._log_unlogged(request, 500, "internal_error")
            raise
        if response.status_code >= 500:
            code = "internal_error"
        elif response.status_code == 422:
            code = "validation_error"
        else:
            code = None
        await self._log_unlogged(request, response.status_code, code)
        return response

    @staticmethod
    async def _log_unlogged(request: Request, status_code: int, error_code: str | None) -> None:
        state = request.state
        principal = getattr(state, "v1_principal", None)
        if not principal or getattr(state, "v1_logged", False):
            return
        state.v1_logged = True
        try:
            from app.db.database import get_db
            from app.services.request_log_service import record_api_request

            provider = request.app.dependency_overrides.get(get_db, get_db)
            gen = provider()
            db = await gen.__anext__()
            try:
                route = request.scope.get("route")
                started = getattr(state, "v1_started_at", time.monotonic())
                await record_api_request(
                    db,
                    organization_id=principal["organization_id"],
                    api_key_id=principal.get("key_id"),
                    request_id=getattr(state, "request_id", None) or uuid.uuid4().hex,
                    method=request.method,
                    path=getattr(route, "path", None) or request.url.path,
                    status_code=status_code,
                    latency_ms=int((time.monotonic() - started) * 1000),
                    error_code=error_code,
                    environment=principal.get("environment"),
                    quota_period=getattr(state, "v1_quota_period", None),
                    admitted_at=getattr(state, "v1_admitted_at", None),
                )
            finally:
                await gen.aclose()
        except Exception:
            logger.exception("Failed to log /v1 request outcome path=%s", request.url.path)


class RateLimitMiddleware(BaseHTTPMiddleware):
    """Org-aware rate limiter with Redis-ready placeholder.

    Reads the per-org rate limit from organization_settings or plan defaults.
    Falls back to a global default when the org cannot be resolved.
    Note: In-memory limiter is suitable for single-process development only.
    For production, configure Redis and replace counters with a centralized store.
    """
    def __init__(self, app, max_requests: int = 100, window_seconds: int = 60):
        super().__init__(app)
        self.default_max_requests = max_requests
        self.window = window_seconds
        self._buckets: Dict[str, list[float]] = defaultdict(list)
        self._rate_cache: Dict[str, int] = {}  # org_id -> max_requests, TTL 30s
        self._cache_time: Dict[str, float] = {}
        # Redis client if configured
        self._redis = None
        if _HAS_AIREDIS and settings.REDIS_URL:
            try:
                self._redis = aioredis.from_url(settings.REDIS_URL, encoding="utf-8", decode_responses=True)
            except Exception:
                self._redis = None

    async def _get_org_limit(self, org_id: str) -> int:
        """Fetch the org's rate limit, cached for 30 seconds."""
        now = time.time()
        cached = self._rate_cache.get(org_id)
        cached_at = self._cache_time.get(org_id, 0)
        if cached is not None and now - cached_at < 30:
            return cached
        try:
            from app.db.database import SessionLocal
            from app.services.billing_service import get_org_rate_limit
            async with SessionLocal() as db:
                limit = await get_org_rate_limit(db, org_id)
            self._rate_cache[org_id] = limit
            self._cache_time[org_id] = now
            return limit
        except Exception:
            return self.default_max_requests

    async def dispatch(self, request: Request, call_next: Callable):
        if request.url.path in EXCLUDED_PATHS or request.method == "OPTIONS":
            return await call_next(request)

        user = getattr(request.state, "current_user", None)
        org_id = (user or {}).get("organization_id") if user else None

        # Only rate-limit authenticated requests with an org_id
        if not org_id:
            return await call_next(request)

        ident = org_id
        max_req = await self._get_org_limit(org_id)

        # Redis-backed fixed-window counter
        if self._redis:
            try:
                current_window = int(time.time() // self.window)
                key = f"rl:{ident}:{current_window}"
                cnt = await self._redis.incr(key)
                if cnt == 1:
                    await self._redis.expire(key, int(self.window) + 1)
                if cnt > max_req:
                    return JSONResponse(status_code=429, content={"error": "rate_limit_exceeded", "limit": max_req, "window_seconds": self.window})
                return await call_next(request)
            except Exception:
                pass

        # fallback in-memory sliding window
        now = time.time()
        window_start = now - self.window
        bucket = self._buckets[ident]
        while bucket and bucket[0] < window_start:
            bucket.pop(0)
        if len(bucket) >= max_req:
            return JSONResponse(status_code=429, content={"error": "rate_limit_exceeded", "limit": max_req, "window_seconds": self.window})
        bucket.append(now)
        return await call_next(request)


# /v1 (API-key) rate limiting lives in app/core/api_key_rate_limit.py.

