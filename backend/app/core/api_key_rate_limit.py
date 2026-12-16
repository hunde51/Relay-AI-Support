"""Two-level rate limiting for ``/v1`` (API-key) requests.

* Organization level: the plan's ``api_rate_limit`` per minute, shared by
  every key of the organization (test and production alike), so creating
  more keys never adds capacity.
* Key level: a per-key per-minute cap (configurable per environment, see
  ``API_KEY_RATE_LIMIT_*``) so one integration cannot starve the others.

One fixed one-minute window. Redis path: a single Lua script checks both
counters and only then increments both, atomically across workers, so a
refused request consumes nothing. Keys:
``relayai:rl:org:<org>:<window>`` and ``relayai:rl:key:<org>:<env>:<key_id>:<window>``.
Every key carries a TTL. If Redis is unset or failing the same policy runs
in process memory (per worker) with a short Redis back-off, mirroring
``app/core/login_rate_limit.py``.

Doc 19: production refuses to start without ``REDIS_URL``. A runtime Redis failure keeps
serving (fail-open is safer than refusing every customer) but logs at error level, counts
``relayai_rate_limiter_fallback_total``, makes ``/health/ready`` report ``degraded``, and divides
both limits by ``WEB_CONCURRENCY`` so the total over all workers stays close to the plan.
"""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from typing import Callable

from app.core.config import settings

logger = logging.getLogger("app.api.ratelimit")

WINDOW_SECONDS = 60
REDIS_BACKOFF_SECONDS = 30.0
MEMORY_MAX_KEYS = 100_000

_CHECK_SCRIPT = """
local o = tonumber(redis.call('GET', KEYS[1]) or '0')
local k = tonumber(redis.call('GET', KEYS[2]) or '0')
if k >= tonumber(ARGV[2]) then return {0, 2, o, k} end
if o >= tonumber(ARGV[1]) then return {0, 1, o, k} end
o = redis.call('INCR', KEYS[1])
if o == 1 then redis.call('EXPIRE', KEYS[1], tonumber(ARGV[3])) end
k = redis.call('INCR', KEYS[2])
if k == 1 then redis.call('EXPIRE', KEYS[2], tonumber(ARGV[3])) end
return {1, 0, o, k}
"""

_SCOPES = {1: "organization", 2: "key"}


@dataclass
class RateDecision:
    allowed: bool
    limited_by: str | None  # "organization" | "key" | None
    limit: int  # the binding limit reported to the client
    remaining: int
    retry_after: int


class ApiKeyRateLimiter:
    def __init__(self, redis_url: str | None, *, prefix: str = "relayai:rl",
                 clock: Callable[[], float] = time.time):
        self.redis_url = redis_url
        self.prefix = prefix
        self._clock = clock
        self._counts: dict[str, tuple[int, int]] = {}  # key -> (window, count)
        self._redis = None
        self._redis_loop = None
        self._script = None
        self._redis_down_until = 0.0

    def _keys(self, org_id: str, environment: str, key_id: str, window: int) -> tuple[str, str]:
        return (
            f"{self.prefix}:org:{org_id}:{window}",
            f"{self.prefix}:key:{org_id}:{environment}:{key_id}:{window}",
        )

    def _client(self):
        if not self.redis_url or time.monotonic() < self._redis_down_until:
            return None
        loop = asyncio.get_running_loop()
        if self._redis is None or self._redis_loop is not loop:
            import redis.asyncio as aioredis

            self._redis = aioredis.from_url(
                self.redis_url, socket_connect_timeout=0.5, socket_timeout=0.5, decode_responses=True
            )
            self._redis_loop = loop
            self._script = self._redis.register_script(_CHECK_SCRIPT)
        return self._redis

    def _redis_failed(self, exc: Exception) -> None:
        self._redis_down_until = time.monotonic() + REDIS_BACKOFF_SECONDS
        self._redis = None
        logger.error("api rate limiter: Redis unavailable (%s); in-process fallback for %ss, limits divided by %s",
                     type(exc).__name__, int(REDIS_BACKOFF_SECONDS), _workers())
        _mark_fallback("api_key")

    def fallback_active(self) -> bool:
        """True while a configured Redis is being bypassed after a failure."""
        return bool(self.redis_url) and time.monotonic() < self._redis_down_until

    def _memory_check(self, org_key: str, key_key: str, window: int,
                      org_limit: int, key_limit: int) -> tuple[int, int, int, int]:
        def current(k: str) -> int:
            w, n = self._counts.get(k, (window, 0))
            return n if w == window else 0

        o, k = current(org_key), current(key_key)
        if k >= key_limit:
            return 0, 2, o, k
        if o >= org_limit:
            return 0, 1, o, k
        if len(self._counts) > MEMORY_MAX_KEYS:
            self._counts = {kk: v for kk, v in self._counts.items() if v[0] == window}
        self._counts[org_key] = (window, o + 1)
        self._counts[key_key] = (window, k + 1)
        return 1, 0, o + 1, k + 1

    async def check(self, *, organization_id: str, environment: str, key_id: str,
                    org_limit: int, key_limit: int) -> RateDecision:
        now = self._clock()
        window = int(now // WINDOW_SECONDS)
        retry_after = max(1, int((window + 1) * WINDOW_SECONDS - now))
        org_key, key_key = self._keys(organization_id, environment, key_id, window)

        result = None
        client = self._client()
        if client is not None:
            try:
                result = await self._script(keys=[org_key, key_key],
                                            args=[org_limit, key_limit, WINDOW_SECONDS + 1])
                result = [int(x) for x in result]
            except Exception as exc:  # noqa: BLE001 — degrade, never raise
                self._redis_failed(exc)
                result = None
        if result is None:
            # Per-process counters: each worker gets its share of the limit.
            workers = _workers()
            org_limit = max(1, org_limit // workers)
            key_limit = max(1, key_limit // workers)
            result = list(self._memory_check(org_key, key_key, window, org_limit, key_limit))

        allowed, scope, org_count, key_count = result
        remaining = max(0, min(org_limit - org_count, key_limit - key_count))
        binding = key_limit if key_limit <= org_limit else org_limit
        if not allowed:
            binding = key_limit if scope == 2 else org_limit
        return RateDecision(
            allowed=bool(allowed), limited_by=_SCOPES.get(scope), limit=binding,
            remaining=remaining, retry_after=retry_after,
        )

    def clear_local_state(self) -> None:
        """Test helper: forget in-process counters and the Redis back-off."""
        self._counts.clear()
        self._redis_down_until = 0.0


def _workers() -> int:
    try:
        return max(1, int(getattr(settings, "WEB_CONCURRENCY", 1) or 1))
    except (TypeError, ValueError):
        return 1


def _mark_fallback(limiter: str) -> None:
    try:
        from app.core.metrics import rate_limiter_fallback_active, rate_limiter_fallback_total

        rate_limiter_fallback_total.labels(limiter=limiter).inc()
        rate_limiter_fallback_active.labels(limiter=limiter).set(1)
    except Exception:  # metrics must never break a request
        pass


_limiter: ApiKeyRateLimiter | None = None


def get_api_key_rate_limiter() -> ApiKeyRateLimiter:
    global _limiter
    if _limiter is None:
        _limiter = ApiKeyRateLimiter(settings.REDIS_URL)
    return _limiter
