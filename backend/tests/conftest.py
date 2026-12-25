"""Shared pytest fixtures for the backend test suite.

Changes from the original:
- Removed reference to DEFAULT_ORG_ID (removed from seed.py).
- Sets PLATFORM_ADMIN_EMAIL/PASSWORD to empty so seed.py skips the DB query
  during the lifespan (the .env file must not leak credentials into tests).
- The in-memory SQLite engine is now created inside the fixture so each
  test gets a clean schema.
- Added a convenience `org_id` and `make_org` fixture so tests can create
  an org without importing seed internals.
- Logging is configured to JSON before tests run so warnings are readable.
"""
import asyncio
import atexit
import os
import shutil
import tempfile
from collections.abc import AsyncGenerator, Generator
from typing import AsyncIterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

# ── Environment setup — must happen BEFORE any app import ────────────────────
# Override everything the .env file might set so tests are hermetic.
# ENV_FILE=none tells pydantic-settings to skip loading .env entirely.
os.environ["ENV_FILE"] = "none"
os.environ["DATABASE_URL"] = "sqlite+aiosqlite:///:memory:"
os.environ["GEMINI_API_KEY"] = "test-key"
os.environ["JWT_SECRET"] = "test-jwt-secret-at-least-32-characters-long"
os.environ["PLATFORM_ADMIN_SECRET"] = "test-platform-secret-at-least-32char"
os.environ["ENVIRONMENT"] = "test"
# Many tests sign up repeatedly from one TestClient IP; the throttle has its own test.
os.environ["SIGNUP_MAX_ATTEMPTS_PER_IP"] = "100000"
os.environ["PASSWORD_RESET_MAX_PER_EMAIL"] = "100000"
os.environ["PASSWORD_RESET_MAX_PER_IP"] = "100000"
# Network-wide sign-in and session-call throttles have their own tests (test_auth_throttles.py).
os.environ["LOGIN_MAX_FAILED_PER_IP"] = "100000"
os.environ["LOGIN_MAX_FAILED_PER_ACCOUNT"] = "100000"
os.environ["AUTH_REFRESH_MAX_PER_IP"] = "100000"
os.environ["AUTH_LOGOUT_MAX_PER_IP"] = "100000"
os.environ["RESEND_API_KEY"] = ""
# Verification gate off unless a test opts in (tests/test_signup_verification.py).
os.environ["EMAIL_VERIFICATION_REQUIRED"] = "false"
# Uploads and the local vector store go to a temporary folder, never to the developer's real ones.
_TEST_DATA = tempfile.mkdtemp(prefix="relayai-tests-")
atexit.register(shutil.rmtree, _TEST_DATA, ignore_errors=True)
os.environ["UPLOAD_DIR"] = os.path.join(_TEST_DATA, "uploads")
os.environ["QDRANT_PATH"] = os.path.join(_TEST_DATA, "qdrant")
# Empty these so seed.py skips the platform_admins query entirely
os.environ["PLATFORM_ADMIN_EMAIL"] = ""
os.environ["PLATFORM_ADMIN_PASSWORD"] = ""
os.environ["PLATFORM_ADMIN_NAME"] = ""
# Doc 20: bootstrap needs a secret of at least 32 characters (tests/platform_support.py uses it).
os.environ["PLATFORM_ADMIN_BOOTSTRAP"] = "test-bootstrap-secret-0123456789abcdef"
os.environ.pop("PLATFORM_ADMIN_MFA_REQUIRED", None)

from app.core.logging_config import configure_logging  # noqa: E402
configure_logging("WARNING")  # quieter test output

from app.db.database import Base, get_db  # noqa: E402
from app.main import app  # noqa: E402


# ── Session factory fixture ──────────────────────────────────────────────────

@pytest.fixture()
def session_factory() -> Generator[async_sessionmaker, None, None]:
    """Provide a fresh in-memory SQLite async session factory.

    Each test that uses this fixture gets a completely empty schema.
    """
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        connect_args={"check_same_thread": False},
    )

    async def _create_tables() -> None:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    asyncio.run(_create_tables())

    factory = async_sessionmaker(engine, expire_on_commit=False)
    yield factory

    async def _dispose() -> None:
        await engine.dispose()

    asyncio.run(_dispose())


# ── TestClient fixture ───────────────────────────────────────────────────────

@pytest.fixture()
def client(session_factory: async_sessionmaker) -> Generator[TestClient, None, None]:
    """FastAPI TestClient that overrides the DB dependency with an in-memory session."""

    async def _override_get_db() -> AsyncIterator[AsyncSession]:
        async with session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = _override_get_db
    with TestClient(app, raise_server_exceptions=False) as test_client:
        yield test_client
    app.dependency_overrides.clear()


# ── Convenience fixtures ─────────────────────────────────────────────────────

TEST_ORG_ID = "ORG-TEST-0001"


@pytest.fixture()
def org_id() -> str:
    """Return a stable test org ID string."""
    return TEST_ORG_ID


@pytest.fixture()
def make_org(session_factory: async_sessionmaker):
    """Return an async callable that inserts a minimal OrganizationORM row."""

    async def _create(org_id: str = TEST_ORG_ID, name: str = "Test Org", slug: str = "test-org"):
        from app.models.org import OrganizationORM, OrganizationSettingsORM
        async with session_factory() as db:
            db.add(OrganizationORM(id=org_id, name=name, slug=slug))
            await db.flush()
            db.add(OrganizationSettingsORM(organization_id=org_id))
            await db.commit()
        return org_id

    return _create


# ── Session factory fixture ──────────────────────────────────────────────────

@pytest.fixture()
def session_factory() -> Generator[async_sessionmaker, None, None]:
    """Provide a fresh in-memory SQLite async session factory.

    Each test that uses this fixture gets a completely empty schema.
    """
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        connect_args={"check_same_thread": False},
    )

    async def _create_tables() -> None:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    asyncio.run(_create_tables())

    factory = async_sessionmaker(engine, expire_on_commit=False)
    yield factory

    async def _dispose() -> None:
        await engine.dispose()

    asyncio.run(_dispose())


# ── TestClient fixture ───────────────────────────────────────────────────────

@pytest.fixture()
def client(session_factory: async_sessionmaker) -> Generator[TestClient, None, None]:
    """FastAPI TestClient that overrides the DB dependency with an in-memory session."""

    async def _override_get_db() -> AsyncIterator[AsyncSession]:
        async with session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = _override_get_db
    with TestClient(app, raise_server_exceptions=False) as test_client:
        yield test_client
    app.dependency_overrides.clear()


# ── Convenience fixtures ─────────────────────────────────────────────────────

TEST_ORG_ID = "ORG-TEST-0001"


@pytest.fixture()
def org_id() -> str:
    """Return a stable test org ID string."""
    return TEST_ORG_ID


@pytest.fixture()
def make_org(session_factory: async_sessionmaker):
    """Return an async callable that inserts a minimal OrganizationORM row."""

    async def _create(org_id: str = TEST_ORG_ID, name: str = "Test Org", slug: str = "test-org"):
        from app.models.org import OrganizationORM, OrganizationSettingsORM
        async with session_factory() as db:
            db.add(OrganizationORM(id=org_id, name=name, slug=slug))
            await db.flush()
            db.add(OrganizationSettingsORM(organization_id=org_id))
            await db.commit()
        return org_id

    return _create


# ── Login throttle isolation ─────────────────────────────────────────────────

@pytest.fixture(autouse=True)
def _reset_login_rate_limiter():
    """Each test starts with no failed-login counters or lockouts."""
    from app.core.login_rate_limit import all_auth_limiters
    from app.services.platform_admin_service import get_platform_login_limiter
    limiters = (*all_auth_limiters(), get_platform_login_limiter())
    for limiter in limiters:
        limiter.clear_local_state()
    yield
    for limiter in limiters:
        limiter.clear_local_state()


@pytest.fixture(autouse=True)
def _no_broker_for_automatic_execution(monkeypatch):
    """Automatic execution is on by default (2026-12-25): tests never reach a real broker. Tests
    about automatic execution record or run the hand-over themselves."""
    from app.services import ai_run_service
    monkeypatch.setattr(ai_run_service, "dispatch_execution", lambda proposal_id: True)


@pytest.fixture(autouse=True)
def _reset_query_embedding_cache():
    """Each test starts without cached query vectors (tests swap the embeddings client)."""
    from app.services import rag_service
    rag_service.clear_query_cache()
    yield
    rag_service.clear_query_cache()


@pytest.fixture(autouse=True)
def _reset_api_key_rate_limiter():
    """Each test starts with empty /v1 rate-limit counters."""
    from app.core.api_key_rate_limit import get_api_key_rate_limiter
    get_api_key_rate_limiter().clear_local_state()
    yield
    get_api_key_rate_limiter().clear_local_state()


@pytest.fixture(autouse=True)
def knowledge_index(monkeypatch):
    """Hermetic vector index for every test (doc 13).

    A real in-memory Qdrant collection with deterministic fake embeddings, so
    ingestion, search and deletion run the real code paths without Gemini or
    an on-disk Qdrant. Tests may patch these seams again (e.g. to simulate an
    outage).
    """
    from types import SimpleNamespace

    from langchain_core.embeddings import DeterministicFakeEmbedding
    from qdrant_client import QdrantClient

    from app.ai_engine import vector_store
    from app.services import rag_service

    client = QdrantClient(location=":memory:")
    collection = "kb_test"
    # Doc 21: 768 dimensions like EMBEDDING_DIMENSIONS, so the real dimension checks run.
    embeddings = DeterministicFakeEmbedding(size=768)
    vector_store.ensure_collection(client, collection, 768)
    monkeypatch.setattr(rag_service, "collection_name", lambda descriptor=None: collection)
    monkeypatch.setattr(rag_service, "get_index", lambda: (client, collection))
    monkeypatch.setattr(rag_service, "get_embeddings", lambda: embeddings)
    yield SimpleNamespace(client=client, collection=collection, embeddings=embeddings)
    client.close()


@pytest.fixture(autouse=True)
def webhook_sandbox(monkeypatch):
    """No real DNS, HTTP or Celery broker for webhooks in any test (doc 17).

    - DNS: ``dns[host]`` = list of addresses (or an exception); unknown hosts resolve to a
      public documentation-safe address, ``*.invalid`` hosts don't resolve.
    - HTTP: every webhook request goes to an ``httpx.MockTransport``; ``handler`` (sync or
      async) decides the response, default 200; ``requests`` records what was sent.
    - Queue: ``_queue`` records (delivery_id, countdown) and reports the broker as
      unavailable (a real ``.delay`` without a broker blocks for ~20 s).
    """
    from types import SimpleNamespace

    import httpx

    from app.core import webhook_policy as wp
    from app.services import webhook_service as ws

    box = SimpleNamespace(dns={}, default_ips=["93.184.216.34"], handler=None, requests=[], queued=[])

    async def fake_resolve(host: str, port: int) -> list[str]:
        if host in box.dns:
            value = box.dns[host]
            if isinstance(value, Exception):
                raise value
            return list(value)
        if host.endswith(".invalid"):
            raise OSError("Name or service not known")
        return list(box.default_ips)

    async def handle(request: httpx.Request) -> httpx.Response:
        box.requests.append(request)
        if box.handler is None:
            return httpx.Response(200, text="ok")
        result = box.handler(request)
        if not isinstance(result, httpx.Response):
            result = await result
        return result

    def fake_queue(delivery_id: str, countdown: int | None = None) -> bool:
        box.queued.append((delivery_id, countdown))
        return False

    monkeypatch.setattr(wp, "resolve_host", fake_resolve)
    monkeypatch.setattr(ws, "_queue", fake_queue)
    monkeypatch.setattr(
        ws, "make_client",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(handle), follow_redirects=False),
    )
    return box
