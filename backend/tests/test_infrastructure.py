"""Infrastructure health-check tests.

These tests verify that the application can connect to its required
dependencies.  They are split into two groups:

unit  — Run against the in-memory SQLite test database (always pass in CI).
infra — Require real Docker Compose services (skipped if services are absent).

Run all:          pytest tests/test_infrastructure.py -v
Run infra only:   pytest tests/test_infrastructure.py -v -m infra
Skip infra:       pytest tests/test_infrastructure.py -v -m "not infra"
"""
import os
import asyncio
import pytest


# ── Helpers ──────────────────────────────────────────────────────────────────

def _require_env(name: str) -> str | None:
    """Return the env var value, or None (used to skip tests when not set)."""
    return os.environ.get(name)


# ── Unit tests (always run) ──────────────────────────────────────────────────

class TestLivenessEndpoint:
    """The /health endpoint must always return 200 {"status": "ok"}."""

    def test_health_ok(self, client):
        resp = client.get("/health")
        assert resp.status_code == 200
        assert resp.json() == {"status": "ok"}

    def test_health_no_auth_required(self, client):
        """Health endpoint must be reachable without an Authorization header."""
        resp = client.get("/health")
        assert resp.status_code == 200


class TestReadinessEndpoint:
    """The /health/ready endpoint runs dependency checks."""

    def test_ready_returns_json(self, client):
        resp = client.get("/health/ready")
        # In the test environment, postgres/redis/qdrant may not be present —
        # the endpoint must still return valid JSON (200 or 503).
        assert resp.status_code in (200, 503)
        body = resp.json()
        assert "status" in body
        assert "checks" in body

    def test_ready_checks_postgres(self, client):
        """The checks dict must include a postgres key."""
        resp = client.get("/health/ready")
        checks = resp.json().get("checks", {})
        assert "postgres" in checks

    def test_ready_checks_migrations(self, client):
        """The checks dict must include a migrations key."""
        resp = client.get("/health/ready")
        checks = resp.json().get("checks", {})
        assert "migrations" in checks


class TestMetricsEndpoint:
    def test_metrics_reachable(self, client):
        resp = client.get("/metrics")
        assert resp.status_code == 200


# ── Integration tests (require Docker Compose services) ───────────────────────

@pytest.mark.infra
class TestPostgreSQLConnection:
    """Verify a live PostgreSQL connection using the DATABASE_URL env var."""

    @pytest.mark.asyncio
    async def test_postgres_ping(self):
        db_url = _require_env("DATABASE_URL")
        if not db_url or "sqlite" in db_url:
            pytest.skip("DATABASE_URL is not a PostgreSQL URL")

        from sqlalchemy.ext.asyncio import create_async_engine
        from sqlalchemy import text

        engine = create_async_engine(db_url)
        async with engine.connect() as conn:
            result = await conn.execute(text("SELECT 1 AS one"))
            row = result.fetchone()
        await engine.dispose()

        assert row is not None
        assert row[0] == 1

    @pytest.mark.asyncio
    async def test_postgres_alembic_version_table(self):
        """The alembic_version table must exist and contain the HEAD revision."""
        db_url = _require_env("DATABASE_URL")
        if not db_url or "sqlite" in db_url:
            pytest.skip("DATABASE_URL is not a PostgreSQL URL")

        from sqlalchemy.ext.asyncio import create_async_engine
        from sqlalchemy import text

        engine = create_async_engine(db_url)
        async with engine.connect() as conn:
            result = await conn.execute(
                text("SELECT version_num FROM alembic_version LIMIT 1")
            )
            row = result.fetchone()
        await engine.dispose()

        assert row is not None, "alembic_version table is empty — migrations have not run"
        # HEAD revision from our migration chain
        assert row[0] == "341393ab628f", (
            f"Expected migration HEAD 341393ab628f, got {row[0]}. "
            "Run `alembic upgrade head` first."
        )


@pytest.mark.infra
class TestRedisConnection:
    """Verify a live Redis connection."""

    @pytest.mark.asyncio
    async def test_redis_ping(self):
        redis_url = _require_env("REDIS_URL")
        if not redis_url:
            pytest.skip("REDIS_URL is not set")

        import redis.asyncio as aioredis  # type: ignore

        r = aioredis.from_url(redis_url, socket_connect_timeout=5)
        try:
            result = await r.ping()
            assert result is True
        finally:
            await r.aclose()

    @pytest.mark.asyncio
    async def test_redis_set_get(self):
        redis_url = _require_env("REDIS_URL")
        if not redis_url:
            pytest.skip("REDIS_URL is not set")

        import redis.asyncio as aioredis  # type: ignore

        r = aioredis.from_url(redis_url, socket_connect_timeout=5)
        try:
            await r.set("relayai:infra_test", "ok", ex=10)
            val = await r.get("relayai:infra_test")
            assert val == b"ok"
        finally:
            await r.delete("relayai:infra_test")
            await r.aclose()


@pytest.mark.infra
class TestQdrantConnection:
    """Verify a live Qdrant connection."""

    @pytest.mark.asyncio
    async def test_qdrant_healthz(self):
        qdrant_url = _require_env("QDRANT_URL")
        if not qdrant_url:
            pytest.skip("QDRANT_URL is not set")

        import httpx

        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.get(f"{qdrant_url}/healthz")

        assert resp.status_code == 200, (
            f"Qdrant /healthz returned {resp.status_code}: {resp.text}"
        )

    @pytest.mark.asyncio
    async def test_qdrant_collections_list(self):
        """The Qdrant client must be able to list collections without error."""
        qdrant_url = _require_env("QDRANT_URL")
        if not qdrant_url:
            pytest.skip("QDRANT_URL is not set")

        from qdrant_client import QdrantClient

        client = QdrantClient(url=qdrant_url, timeout=10)
        collections = client.get_collections()
        # Just verify the response is a valid object; it may be empty
        assert hasattr(collections, "collections")


@pytest.mark.infra
class TestCeleryWorker:
    """Verify the Celery worker is running and can process tasks."""

    def test_celery_ping(self):
        redis_url = _require_env("REDIS_URL")
        if not redis_url:
            pytest.skip("REDIS_URL is not set (Celery broker unavailable)")

        from app.background.celery_app import celery_app

        inspector = celery_app.control.inspect(timeout=10)
        ping_response = inspector.ping()

        assert ping_response, (
            "No Celery workers responded to ping. "
            "Is the celery_worker service running?"
        )
        # At least one worker must have responded
        assert len(ping_response) >= 1

    def test_celery_active_queues(self):
        redis_url = _require_env("REDIS_URL")
        if not redis_url:
            pytest.skip("REDIS_URL is not set")

        from app.background.celery_app import celery_app

        inspector = celery_app.control.inspect(timeout=10)
        active_queues = inspector.active_queues()

        assert active_queues, "No Celery worker reported active queues"


@pytest.mark.infra
class TestAlembicMigrations:
    """Verify Alembic can report migration state without errors."""

    def test_alembic_current(self):
        db_url = _require_env("DATABASE_URL")
        if not db_url or "sqlite" in db_url:
            pytest.skip("DATABASE_URL is not a PostgreSQL URL")

        # Verify the alembic chain is consistent (no branching, all revisions present)
        from alembic.config import Config
        from alembic.runtime.migration import MigrationContext
        from alembic.script import ScriptDirectory
        import sqlalchemy

        alembic_cfg = Config("alembic.ini")
        script = ScriptDirectory.from_config(alembic_cfg)

        # Synchronous check using psycopg2-style URL
        sync_url = db_url.replace("+asyncpg", "").replace("+aiosqlite", "")
        engine = sqlalchemy.create_engine(sync_url)
        with engine.connect() as conn:
            context = MigrationContext.configure(conn)
            current_heads = context.get_current_heads()

        engine.dispose()

        expected_head = script.get_current_head()
        assert expected_head in current_heads, (
            f"Database is at {current_heads}, expected HEAD {expected_head}. "
            "Run `alembic upgrade head` to apply pending migrations."
        )
