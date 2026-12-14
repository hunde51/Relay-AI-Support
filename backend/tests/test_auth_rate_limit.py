"""Stage D — failed-login throttling.

Endpoint tests run against the real limiter singleton (in-process backend, as
REDIS_URL is unset in the test environment). Policy edge cases use an
injected clock. Live-Redis tests are opt-in via RELAYAI_TEST_REDIS_URL.
"""
import asyncio
import os
import secrets
import time

import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.core.login_rate_limit import LoginRateLimiter, get_login_rate_limiter

STRONG = "CorrectHorse-42!"
WRONG = "Wrong-password-99"
LIMIT = settings.LOGIN_MAX_FAILED_ATTEMPTS


def _signup(client, org_name: str, email: str):
    resp = client.post("/organizations", json={
        "org_name": org_name, "admin_email": email, "admin_name": "Owner", "password": STRONG})
    assert resp.status_code == 201, resp.text


def _login(client, email, password=STRONG, **kw):
    return client.post("/auth/login", json={"email": email, "password": password}, **kw)


def _fail(client, email, times=LIMIT, **kw):
    return [_login(client, email, WRONG, **kw).status_code for _ in range(times)]


@pytest.fixture()
def other_ip_client(client):
    """A second client sharing the same app/DB but connecting from another IP."""
    with TestClient(client.app, raise_server_exceptions=False, client=("203.0.113.9", 5555)) as c:
        yield c


def test_test_environment_uses_in_process_backend():
    assert get_login_rate_limiter().redis_url is None


# ── Endpoint behaviour ───────────────────────────────────────────────────────

def test_lockout_after_max_failures_blocks_even_correct_password(client):
    _signup(client, "Lock Co", "owner@lock.example.com")
    assert _fail(client, "owner@lock.example.com") == [401] * LIMIT

    resp = _login(client, "owner@lock.example.com")  # correct password
    assert resp.status_code == 429
    body = resp.json()
    assert "access_token" not in body
    assert set(body["detail"]) == {"code", "message", "field_errors", "request_id"}
    assert body["detail"]["code"] == "too_many_login_attempts"
    retry_after = int(resp.headers["Retry-After"])
    assert 0 < retry_after <= settings.LOGIN_LOCKOUT_SECONDS
    # Generic: says nothing about whether the password or account was right.
    assert "password" not in body["detail"]["message"].lower()


def test_failures_below_limit_do_not_lock(client):
    _signup(client, "Almost", "owner@almost.example.com")
    assert _fail(client, "owner@almost.example.com", LIMIT - 1) == [401] * (LIMIT - 1)
    assert _login(client, "owner@almost.example.com").status_code == 200


def test_success_clears_failure_counter(client):
    _signup(client, "Clear Co", "owner@clear.example.com")
    _fail(client, "owner@clear.example.com", LIMIT - 1)
    assert _login(client, "owner@clear.example.com").status_code == 200
    # Counter restarted: another LIMIT-1 failures still don't lock.
    assert _fail(client, "owner@clear.example.com", LIMIT - 1) == [401] * (LIMIT - 1)
    assert _login(client, "owner@clear.example.com").status_code == 200


def test_attacker_on_another_ip_cannot_lock_out_the_user(client, other_ip_client):
    _signup(client, "Victim Co", "victim@iso.example.com")
    _fail(other_ip_client, "victim@iso.example.com")
    assert _login(other_ip_client, "victim@iso.example.com").status_code == 429
    # The real user, on their own IP, is unaffected.
    assert _login(client, "victim@iso.example.com").status_code == 200


def test_lockout_is_per_account(client):
    _signup(client, "Acct A", "a@peracct.example.com")
    _signup(client, "Acct B", "b@peracct.example.com")
    _fail(client, "a@peracct.example.com")
    assert _login(client, "a@peracct.example.com").status_code == 429
    assert _login(client, "b@peracct.example.com").status_code == 200


def test_email_case_variants_share_one_counter(client):
    _signup(client, "Case Co", "owner@case.example.com")
    variants = ["Owner@Case.example.com", " OWNER@case.example.com", "owner@CASE.example.com ",
                "owner@case.example.com", "OwNeR@cAsE.example.com"]
    assert [_login(client, v, WRONG).status_code for v in variants[:LIMIT]] == [401] * LIMIT
    assert _login(client, "owner@case.example.com").status_code == 429


def test_unknown_accounts_are_throttled_identically(client):
    """Throttling must not reveal whether an email is registered."""
    codes = _fail(client, "ghost@nowhere.example.com")
    assert codes == [401] * LIMIT
    resp = _login(client, "ghost@nowhere.example.com")
    assert resp.status_code == 429
    assert resp.json()["detail"]["code"] == "too_many_login_attempts"


def test_spoofed_forwarded_for_does_not_reset_the_key(client):
    _signup(client, "Spoof Co", "owner@spoof.example.com")
    for i in range(LIMIT):
        assert _login(client, "owner@spoof.example.com", WRONG,
                      headers={"X-Forwarded-For": f"198.51.100.{i}"}).status_code == 401
    resp = _login(client, "owner@spoof.example.com", headers={"X-Forwarded-For": "198.51.100.200"})
    assert resp.status_code == 429


def test_overlong_password_counts_as_failure(client):
    _signup(client, "Long Co", "owner@longfail.example.com")
    for _ in range(LIMIT):
        assert _login(client, "owner@longfail.example.com", "x" * 100).status_code == 401
    assert _login(client, "owner@longfail.example.com").status_code == 429


# ── Policy unit tests (injected clock, in-process backend) ───────────────────

class _Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def _limiter(clock, **kw):
    params = dict(max_attempts=5, window_seconds=900, lockout_seconds=900)
    params.update(kw)
    return LoginRateLimiter(None, clock=clock, **params)


def test_lock_expires_after_lockout_period():
    clock = _Clock()
    lim = _limiter(clock)

    async def run():
        for i in range(5):
            locked = await lim.register_failure("u@x.com", "1.1.1.1")
        assert locked == 900
        assert await lim.locked_for("u@x.com", "1.1.1.1") == 900
        clock.now += 899
        assert await lim.locked_for("u@x.com", "1.1.1.1") == 1
        clock.now += 1
        assert await lim.locked_for("u@x.com", "1.1.1.1") == 0
        # A fresh window afterwards: one failure does not re-lock.
        assert await lim.register_failure("u@x.com", "1.1.1.1") == 0
    asyncio.run(run())


def test_failures_outside_window_do_not_accumulate():
    clock = _Clock()
    lim = _limiter(clock)

    async def run():
        for _ in range(4):
            await lim.register_failure("u@x.com", "1.1.1.1")
        clock.now += 901  # window elapsed
        for _ in range(4):
            assert await lim.register_failure("u@x.com", "1.1.1.1") == 0
        assert await lim.locked_for("u@x.com", "1.1.1.1") == 0
    asyncio.run(run())


def test_subject_hash_hides_email_and_separates_ip():
    s1 = LoginRateLimiter.subject("alice@example.com", "1.1.1.1")
    s2 = LoginRateLimiter.subject("alice@example.com", "2.2.2.2")
    assert s1 != s2 and "alice" not in s1 and len(s1) == 64


def test_unreachable_redis_degrades_to_in_process_policy():
    """Redis down: no exception, no fail-open, no global lockout, and quick."""
    clock = _Clock()
    lim = LoginRateLimiter("redis://127.0.0.1:1/0", max_attempts=5, window_seconds=900,
                           lockout_seconds=900, clock=clock)

    async def run():
        started = time.monotonic()
        results = [await lim.register_failure("u@x.com", "1.1.1.1") for _ in range(5)]
        assert results[-1] == 900                     # still throttles (not fail-open)
        assert await lim.locked_for("u@x.com", "1.1.1.1") == 900
        assert await lim.locked_for("other@x.com", "1.1.1.1") == 0  # not fail-closed
        assert time.monotonic() - started < 3          # back-off avoids per-call timeouts
        clock.now += 900
        assert await lim.locked_for("u@x.com", "1.1.1.1") == 0  # lock is not permanent
    asyncio.run(run())


# ── Live Redis (opt-in) ──────────────────────────────────────────────────────

REDIS_URL = os.environ.get("RELAYAI_TEST_REDIS_URL")
live_redis = pytest.mark.skipif(not REDIS_URL, reason="RELAYAI_TEST_REDIS_URL not set")


def _redis_limiter(prefix, **kw):
    params = dict(max_attempts=5, window_seconds=60, lockout_seconds=60)
    params.update(kw)
    return LoginRateLimiter(REDIS_URL, prefix=prefix, **params)


async def _cleanup(prefix):
    import redis.asyncio as aioredis
    r = aioredis.from_url(REDIS_URL)
    keys = [k async for k in r.scan_iter(f"{prefix}:*")]
    if keys:
        await r.delete(*keys)
    await r.aclose()


@live_redis
def test_redis_lock_shared_across_workers_and_keys_have_ttl():
    prefix = f"relayai:test:{secrets.token_hex(4)}"

    async def run():
        import redis.asyncio as aioredis
        worker_a, worker_b = _redis_limiter(prefix), _redis_limiter(prefix)
        try:
            for _ in range(3):
                assert await worker_a.register_failure("u@x.com", "1.1.1.1") == 0
            assert await worker_b.register_failure("u@x.com", "1.1.1.1") == 0
            assert await worker_b.register_failure("u@x.com", "1.1.1.1") == 60
            assert 0 < await worker_a.locked_for("u@x.com", "1.1.1.1") <= 60
            r = aioredis.from_url(REDIS_URL, decode_responses=True)
            keys = [k async for k in r.scan_iter(f"{prefix}:*")]
            assert keys and all("u@x.com" not in k for k in keys)
            ttls = [await r.ttl(k) for k in keys]
            assert all(t > 0 for t in ttls)  # nothing can lock forever
            await r.aclose()
        finally:
            await _cleanup(prefix)
    asyncio.run(run())


@live_redis
def test_redis_concurrent_failures_lock_exactly_once():
    prefix = f"relayai:test:{secrets.token_hex(4)}"

    async def run():
        lim = _redis_limiter(prefix)
        try:
            results = await asyncio.gather(*[lim.register_failure("c@x.com", "9.9.9.9") for _ in range(5)])
            assert sorted(results) == [0, 0, 0, 0, 60]
        finally:
            await _cleanup(prefix)
    asyncio.run(run())


@live_redis
def test_redis_lock_expires_and_reset_clears_counter():
    prefix = f"relayai:test:{secrets.token_hex(4)}"

    async def run():
        lim = _redis_limiter(prefix, max_attempts=3, window_seconds=1, lockout_seconds=1)
        try:
            await lim.register_failure("e@x.com", "1.1.1.1")
            await lim.register_failure("e@x.com", "1.1.1.1")
            await lim.reset("e@x.com", "1.1.1.1")
            assert await lim.register_failure("e@x.com", "1.1.1.1") == 0  # counter restarted
            for _ in range(2):
                last = await lim.register_failure("e@x.com", "1.1.1.1")
            assert last == 1
            assert await lim.locked_for("e@x.com", "1.1.1.1") >= 1
            await asyncio.sleep(1.3)
            assert await lim.locked_for("e@x.com", "1.1.1.1") == 0
        finally:
            await _cleanup(prefix)
    asyncio.run(run())


@live_redis
def test_login_endpoint_lockout_through_real_redis(client, monkeypatch):
    import app.core.login_rate_limit as rl
    prefix = f"relayai:test:{secrets.token_hex(4)}"
    monkeypatch.setattr(rl, "_limiter", _redis_limiter(prefix))
    try:
        _signup(client, "Redis Lock", "owner@redislock.example.com")
        assert _fail(client, "owner@redislock.example.com") == [401] * 5
        resp = _login(client, "owner@redislock.example.com")
        assert resp.status_code == 429
        assert 0 < int(resp.headers["Retry-After"]) <= 60
        assert rl._limiter._redis_down_until == 0.0, "Redis path was not used"
    finally:
        asyncio.run(_cleanup(prefix))
