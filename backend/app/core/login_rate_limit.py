"""Failed-login throttling for the portal login endpoint.

Policy (configurable): ``LOGIN_MAX_FAILED_ATTEMPTS`` failures within
``LOGIN_FAILURE_WINDOW_SECONDS`` lock the (account, client IP) pair for
``LOGIN_LOCKOUT_SECONDS``. Locked attempts get 429 before any password check.

Design notes
* The key is SHA-256(normalized email + NUL + IP): raw emails never reach
  Redis, and an attacker on another IP cannot lock the real user out.
  Unknown emails are counted too, so throttling reveals nothing about which
  accounts exist.
* Redis path: one Lua script per failure (INCR, EXPIRE on first hit, SET the
  lock with EX and drop the counter once the limit is hit) — atomic across
  workers. Every key has a TTL, so nothing can lock permanently.
* Failure handling: if Redis is unset or erroring, the same policy runs in
  process memory (per worker), and Redis is skipped for a short back-off so a
  dead Redis never adds latency to every login. It neither fails open
  (throttle disappears) nor fails closed (everyone locked out).
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import math
import time
from collections import OrderedDict
from typing import Callable

from app.core.config import settings

logger = logging.getLogger("app.auth.ratelimit")

_FAILURE_SCRIPT = """
local n = redis.call('INCR', KEYS[1])
if n == 1 then
  redis.call('EXPIRE', KEYS[1], tonumber(ARGV[1]))
end
if n >= tonumber(ARGV[2]) then
  redis.call('SET', KEYS[2], '1', 'EX', tonumber(ARGV[3]))
  redis.call('DEL', KEYS[1])
  return tonumber(ARGV[3])
end
return 0
"""

REDIS_BACKOFF_SECONDS = 30.0
MEMORY_MAX_KEYS = 50_000


class _MemoryBackend:
    """Same policy as the Redis script, for one process. Bounded in size."""

    def __init__(self, clock: Callable[[], float]):
        self._clock = clock
        self._failures: OrderedDict[str, tuple[int, float]] = OrderedDict()  # key -> (count, window_end)
        self._locks: OrderedDict[str, float] = OrderedDict()  # key -> lock_end

    def _prune(self) -> None:
        now = self._clock()
        for store in (self._failures, self._locks):
            if len(store) <= MEMORY_MAX_KEYS:
                continue
            for k in [k for k, v in store.items() if (v[1] if isinstance(v, tuple) else v) <= now]:
                del store[k]
            while len(store) > MEMORY_MAX_KEYS:
                store.popitem(last=False)

    def locked_for(self, key: str) -> int:
        end = self._locks.get(key)
        if end is None:
            return 0
        remaining = end - self._clock()
        if remaining <= 0:
            del self._locks[key]
            return 0
        return max(1, math.ceil(remaining))

    def register_failure(self, key: str, max_attempts: int, window: int, lockout: int) -> int:
        now = self._clock()
        count, window_end = self._failures.get(key, (0, 0.0))
        if window_end <= now:
            count, window_end = 0, now + window
        count += 1
        if count >= max_attempts:
            self._failures.pop(key, None)
            self._locks[key] = now + lockout
            self._prune()
            return lockout
        self._failures[key] = (count, window_end)
        self._prune()
        return 0

    def reset(self, key: str) -> None:
        self._failures.pop(key, None)

    def unlock(self, key: str) -> None:
        self._locks.pop(key, None)

    def clear(self) -> None:
        self._failures.clear()
        self._locks.clear()


class LoginRateLimiter:
    def __init__(
        self,
        redis_url: str | None,
        *,
        max_attempts: int,
        window_seconds: int,
        lockout_seconds: int,
        prefix: str = "relayai:login",
        clock: Callable[[], float] = time.monotonic,
    ):
        self.redis_url = redis_url
        self.max_attempts = max_attempts
        self.window_seconds = window_seconds
        self.lockout_seconds = lockout_seconds
        self.prefix = prefix
        self._clock = clock
        self._memory = _MemoryBackend(clock)
        self._redis = None
        self._redis_loop = None
        self._script = None
        self._redis_down_until = 0.0

    # ── keys ──────────────────────────────────────────────────────────────
    @staticmethod
    def subject(email: str, ip: str | None) -> str:
        return hashlib.sha256(f"{email}\x00{ip or 'unknown'}".encode("utf-8")).hexdigest()

    def _keys(self, subject: str) -> tuple[str, str]:
        return f"{self.prefix}:fail:{subject}", f"{self.prefix}:lock:{subject}"

    # ── redis plumbing ───────────────────────────────────────────────────
    def _client(self):
        if not self.redis_url or self._clock() < self._redis_down_until:
            return None
        loop = asyncio.get_running_loop()
        if self._redis is None or self._redis_loop is not loop:
            import redis.asyncio as aioredis

            self._redis = aioredis.from_url(
                self.redis_url, socket_connect_timeout=0.5, socket_timeout=0.5, decode_responses=True
            )
            self._redis_loop = loop
            self._script = self._redis.register_script(_FAILURE_SCRIPT)
        return self._redis

    def _redis_failed(self, exc: Exception) -> None:
        self._redis_down_until = self._clock() + REDIS_BACKOFF_SECONDS
        self._redis = None
        logger.error(
            "login rate limiter: Redis unavailable (%s); using in-process limiter for %ss",
            type(exc).__name__, int(REDIS_BACKOFF_SECONDS),
        )
        from app.core.api_key_rate_limit import _mark_fallback

        _mark_fallback("login")

    def fallback_active(self) -> bool:
        """True while a configured Redis is being bypassed after a failure (doc 19)."""
        return bool(self.redis_url) and self._clock() < self._redis_down_until

    # ── public API ───────────────────────────────────────────────────────
    async def locked_for(self, email: str, ip: str | None) -> int:
        """Seconds until this (account, IP) may try again; 0 if not locked."""
        subject = self.subject(email, ip)
        # A lock recorded in memory during a Redis outage stays honoured after
        # Redis recovers, so the stricter of the two wins.
        local = self._memory.locked_for(subject)
        client = self._client()
        if client is not None:
            try:
                ttl = await client.ttl(self._keys(subject)[1])
                return max(local, int(ttl) if ttl and ttl > 0 else 0)
            except Exception as exc:  # noqa: BLE001 — any Redis failure degrades, never raises
                self._redis_failed(exc)
        return local

    async def register_failure(self, email: str, ip: str | None) -> int:
        """Record one failed attempt. Returns the lockout length if it just locked."""
        subject = self.subject(email, ip)
        client = self._client()
        if client is not None:
            try:
                fail_key, lock_key = self._keys(subject)
                result = await self._script(
                    keys=[fail_key, lock_key],
                    args=[self.window_seconds, self.max_attempts, self.lockout_seconds],
                )
                return int(result or 0)
            except Exception as exc:  # noqa: BLE001
                self._redis_failed(exc)
        # Doc 19: per-process memory → each worker allows its share of the attempts.
        from app.core.api_key_rate_limit import _workers

        attempts = max(1, self.max_attempts // _workers())
        return self._memory.register_failure(subject, attempts, self.window_seconds, self.lockout_seconds)

    async def reset(self, email: str, ip: str | None) -> None:
        """Clear the failure counter after a successful authentication."""
        subject = self.subject(email, ip)
        self._memory.reset(subject)
        client = self._client()
        if client is not None:
            try:
                await client.delete(self._keys(subject)[0])
            except Exception as exc:  # noqa: BLE001
                self._redis_failed(exc)

    async def unlock(self, email: str, ip: str | None) -> None:
        """Lift an active lockout and its counter (e.g. after a password reset)."""
        subject = self.subject(email, ip)
        self._memory.reset(subject)
        self._memory.unlock(subject)
        client = self._client()
        if client is not None:
            try:
                await client.delete(*self._keys(subject))
            except Exception as exc:  # noqa: BLE001
                self._redis_failed(exc)

    def clear_local_state(self) -> None:
        """Test helper: forget in-process counters/locks and the Redis back-off."""
        self._memory.clear()
        self._redis_down_until = 0.0


_limiter: LoginRateLimiter | None = None


def get_login_rate_limiter() -> LoginRateLimiter:
    global _limiter
    if _limiter is None:
        _limiter = LoginRateLimiter(
            settings.REDIS_URL,
            max_attempts=int(settings.LOGIN_MAX_FAILED_ATTEMPTS),
            window_seconds=int(settings.LOGIN_FAILURE_WINDOW_SECONDS),
            lockout_seconds=int(settings.LOGIN_LOCKOUT_SECONDS),
        )
    return _limiter


# The same fixed-window limiter also throttles signups (per client IP) and
# verification-email resends (per user). Every counted attempt is recorded
# through ``register_failure``; ``locked_for`` is checked before the work.
SIGNUP_SUBJECT = "signup"

_signup_limiter: LoginRateLimiter | None = None
_verify_resend_limiter: LoginRateLimiter | None = None


def get_signup_rate_limiter() -> LoginRateLimiter:
    global _signup_limiter
    if _signup_limiter is None:
        _signup_limiter = LoginRateLimiter(
            settings.REDIS_URL,
            max_attempts=int(settings.SIGNUP_MAX_ATTEMPTS_PER_IP),
            window_seconds=int(settings.SIGNUP_WINDOW_SECONDS),
            lockout_seconds=int(settings.SIGNUP_LOCKOUT_SECONDS),
            prefix="relayai:signup",
        )
    return _signup_limiter


def get_verify_resend_rate_limiter() -> LoginRateLimiter:
    global _verify_resend_limiter
    if _verify_resend_limiter is None:
        window = int(settings.VERIFY_EMAIL_RESEND_WINDOW_SECONDS)
        _verify_resend_limiter = LoginRateLimiter(
            settings.REDIS_URL,
            max_attempts=int(settings.VERIFY_EMAIL_RESEND_MAX),
            window_seconds=window,
            lockout_seconds=window,
            prefix="relayai:verify-resend",
        )
    return _verify_resend_limiter


_reset_email_limiter: LoginRateLimiter | None = None
_reset_ip_limiter: LoginRateLimiter | None = None


def get_password_reset_limiters() -> tuple[LoginRateLimiter, LoginRateLimiter]:
    """(per address, per client IP) throttles for POST /auth/forgot-password."""
    global _reset_email_limiter, _reset_ip_limiter
    window = int(settings.PASSWORD_RESET_WINDOW_SECONDS)
    if _reset_email_limiter is None:
        _reset_email_limiter = LoginRateLimiter(
            settings.REDIS_URL, max_attempts=int(settings.PASSWORD_RESET_MAX_PER_EMAIL),
            window_seconds=window, lockout_seconds=window, prefix="relayai:reset-email",
        )
    if _reset_ip_limiter is None:
        _reset_ip_limiter = LoginRateLimiter(
            settings.REDIS_URL, max_attempts=int(settings.PASSWORD_RESET_MAX_PER_IP),
            window_seconds=window, lockout_seconds=window, prefix="relayai:reset-ip",
        )
    return _reset_email_limiter, _reset_ip_limiter


# Sign-in also counts failures per network (across accounts) and per account
# (across networks); refresh and sign-out count every call per network.
LOGIN_IP_SUBJECT = "login-ip"
REFRESH_SUBJECT = "refresh"
LOGOUT_SUBJECT = "logout"
_extra_limiters: dict[str, LoginRateLimiter] = {}


def _cached_limiter(prefix: str, max_attempts: int, window: int, lockout: int) -> LoginRateLimiter:
    limiter = _extra_limiters.get(prefix)
    if limiter is None:
        limiter = LoginRateLimiter(
            settings.REDIS_URL, max_attempts=max_attempts,
            window_seconds=window, lockout_seconds=lockout, prefix=prefix,
        )
        _extra_limiters[prefix] = limiter
    return limiter


def get_login_ip_limiter() -> LoginRateLimiter:
    """Failed sign-ins from one client IP, whatever account they target."""
    return _cached_limiter(
        "relayai:login-ip", int(settings.LOGIN_MAX_FAILED_PER_IP),
        int(settings.LOGIN_IP_WINDOW_SECONDS), int(settings.LOGIN_LOCKOUT_SECONDS),
    )


def get_login_account_limiter() -> LoginRateLimiter:
    """Failed sign-ins against one account, from every client IP."""
    return _cached_limiter(
        "relayai:login-account", int(settings.LOGIN_MAX_FAILED_PER_ACCOUNT),
        int(settings.LOGIN_ACCOUNT_WINDOW_SECONDS), int(settings.LOGIN_LOCKOUT_SECONDS),
    )


def get_session_call_limiters() -> tuple[LoginRateLimiter, LoginRateLimiter]:
    """(refresh, logout) request throttles per client IP."""
    window = int(settings.AUTH_SESSION_WINDOW_SECONDS)
    return (
        _cached_limiter("relayai:refresh-ip", int(settings.AUTH_REFRESH_MAX_PER_IP), window, window),
        _cached_limiter("relayai:logout-ip", int(settings.AUTH_LOGOUT_MAX_PER_IP), window, window),
    )


def all_auth_limiters() -> list[LoginRateLimiter]:
    """Every limiter of this module (tests clear them between cases)."""
    get_login_ip_limiter()
    get_login_account_limiter()
    get_session_call_limiters()
    return [
        get_login_rate_limiter(), get_signup_rate_limiter(), get_verify_resend_rate_limiter(),
        *get_password_reset_limiters(), *_extra_limiters.values(),
    ]
