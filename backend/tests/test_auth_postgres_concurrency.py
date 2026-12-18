"""Stage B — real concurrent signups against PostgreSQL (opt-in).

SQLite serialises writers, so the in-memory suite can only *simulate* the race
between signup's pre-checks and its INSERTs. This module fires genuinely
concurrent requests at a throwaway PostgreSQL database to prove the unique
indexes + IntegrityError handling hold under contention.

Opt in by pointing RELAYAI_TEST_PG_URL at a server whose role may CREATE
DATABASE, e.g. ``postgresql+asyncpg://user:pass@127.0.0.1/postgres``. A fresh
database ``relayai_authtest_<random>`` is created and dropped; the database
named in the URL is only used to issue CREATE/DROP DATABASE.
"""
import asyncio
import os
import secrets

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

PG_URL = os.environ.get("RELAYAI_TEST_PG_URL")
pytestmark = pytest.mark.skipif(not PG_URL, reason="RELAYAI_TEST_PG_URL not set")

STRONG = "CorrectHorse-42!"
CONCURRENCY = 8


async def _with_temp_database(body):
    import httpx

    from app.db.database import Base, get_db
    from app.main import app

    admin_url = make_url(PG_URL)
    db_name = f"relayai_authtest_{secrets.token_hex(4)}"
    admin_engine = create_async_engine(admin_url, isolation_level="AUTOCOMMIT")
    async with admin_engine.connect() as conn:
        await conn.execute(text(f'CREATE DATABASE "{db_name}"'))
    engine = create_async_engine(admin_url.set(database=db_name), pool_size=CONCURRENCY + 2)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        factory = async_sessionmaker(engine, expire_on_commit=False)

        async def _override_get_db():
            async with factory() as session:
                yield session

        app.dependency_overrides[get_db] = _override_get_db
        try:
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                await body(client, factory)
        finally:
            app.dependency_overrides.pop(get_db, None)
    finally:
        await engine.dispose()
        async with admin_engine.connect() as conn:
            await conn.execute(text(f'DROP DATABASE IF EXISTS "{db_name}" WITH (FORCE)'))
        await admin_engine.dispose()


async def _count(factory, model, *where):
    async with factory() as db:
        return (await db.execute(select(func.count()).select_from(model).where(*where))).scalar_one()


def _signup(client, org_name, email):
    return client.post("/organizations", json={
        "org_name": org_name, "admin_email": email, "admin_name": "Owner", "password": STRONG,
    })


def test_concurrent_signups_same_email_exactly_one_wins():
    from app.models.org import OrganizationORM, OrganizationSettingsORM, UserORM

    async def body(client, factory):
        responses = await asyncio.gather(*[
            _signup(client, f"Concurrent Co {i}", "Same@Concurrent.example.com")
            for i in range(CONCURRENCY)
        ])
        statuses = sorted(r.status_code for r in responses)
        assert statuses == [201] + [409] * (CONCURRENCY - 1), statuses
        for r in responses:
            if r.status_code == 409:
                assert r.json()["detail"]["code"] == "email_already_registered"
                assert "duplicate key" not in r.text and "constraint" not in r.text
        assert await _count(factory, UserORM, UserORM.email == "same@concurrent.example.com") == 1
        # Losers' organizations (and their settings rows) were rolled back.
        assert await _count(factory, OrganizationORM) == 1
        assert await _count(factory, OrganizationSettingsORM) == 1

    asyncio.run(_with_temp_database(body))


def test_concurrent_signups_same_org_name_all_get_unique_slugs():
    """Same name, simultaneous signups: every one succeeds with a distinct slug
    (IntegrityError on the slug index -> rollback -> retry with next suffix)."""
    from app.models.org import OrganizationORM, OrganizationSettingsORM, UserORM

    async def body(client, factory):
        responses = await asyncio.gather(*[
            _signup(client, "Contested Name", f"owner{i}@contested.example.com")
            for i in range(CONCURRENCY)
        ])
        assert [r.status_code for r in responses] == [201] * CONCURRENCY, [r.text for r in responses]
        async with factory() as db:
            slugs = [r[0] for r in await db.execute(select(OrganizationORM.slug))]
        assert len(slugs) == len(set(slugs)) == CONCURRENCY
        assert "contested-name" in slugs
        assert await _count(factory, UserORM) == CONCURRENCY
        assert await _count(factory, OrganizationSettingsORM) == CONCURRENCY

    asyncio.run(_with_temp_database(body))


def test_concurrent_refresh_with_same_token_exactly_one_rotation():
    """The conditional UPDATE lets only one caller consume a refresh token;
    simultaneous duplicates are treated as reuse and revoke everything."""
    from app.models.org import RefreshSessionORM

    async def body(client, factory):
        signup = await _signup(client, "Refresh Race", "owner@refreshrace.example.com")
        raw = signup.json()["refresh_token"]
        responses = await asyncio.gather(*[
            client.post("/auth/refresh", json={"refresh_token": raw}) for _ in range(CONCURRENCY)
        ])
        statuses = sorted(r.status_code for r in responses)
        assert statuses.count(200) <= 1, statuses
        assert all(s in (200, 401) for s in statuses), statuses
        assert statuses.count(401) >= CONCURRENCY - 1
        # Duplicate presentation == theft signal: no session may remain usable.
        assert await _count(factory, RefreshSessionORM, RefreshSessionORM.status == "active") == 0
        winner = [r for r in responses if r.status_code == 200]
        if winner:
            again = await client.post("/auth/refresh", json={"refresh_token": winner[0].json()["refresh_token"]})
            assert again.status_code == 401

    asyncio.run(_with_temp_database(body))


def test_concurrent_acceptance_of_one_invitation_creates_one_member(monkeypatch):
    from app.models.org import UserORM

    sent = []
    monkeypatch.setattr("app.api.invitations.send_invitation_email", lambda **kw: sent.append(kw) or True)

    async def body(client, factory):
        owner = (await _signup(client, "Invite Race", "owner@invite-race.example.com")).json()
        r = await client.post("/invitations", json={"email": "racer@invite-race.example.com", "role": "developer"},
                              headers={"Authorization": f"Bearer {owner['access_token']}"})
        assert r.status_code == 201, r.text
        token = sent[-1]["plain_token"]
        results = await asyncio.gather(*[
            client.post("/invitations/accept", json={"token": token, "name": f"R{i}", "password": STRONG})
            for i in range(CONCURRENCY)
        ])
        codes = sorted(r.status_code for r in results)
        assert codes.count(200) == 1, codes
        assert all(c in (200, 400, 409) for c in codes), codes
        assert await _count(factory, UserORM, UserORM.email == "racer@invite-race.example.com") == 1

    asyncio.run(_with_temp_database(body))


def test_concurrent_mutual_admin_demotion_keeps_one_admin(monkeypatch):
    """Two admins demote each other at the same time: the org row lock means
    exactly one demotion succeeds and one active admin always remains."""
    from app.models.org import UserORM

    sent = []
    monkeypatch.setattr("app.api.invitations.send_invitation_email", lambda **kw: sent.append(kw) or True)

    async def body(client, factory):
        a = (await _signup(client, "Admin Race", "a@admin-race.example.com")).json()
        r = await client.post("/invitations", json={"email": "b@admin-race.example.com", "role": "admin"},
                              headers={"Authorization": f"Bearer {a['access_token']}"})
        assert r.status_code == 201, r.text
        b = (await client.post("/invitations/accept",
                               json={"token": sent[-1]["plain_token"], "name": "B", "password": STRONG})).json()
        ha = {"Authorization": f"Bearer {a['access_token']}"}
        hb = {"Authorization": f"Bearer {b['access_token']}"}
        r1, r2 = await asyncio.gather(
            client.patch(f"/members/{b['user_id']}/role", json={"role": "viewer"}, headers=ha),
            client.patch(f"/members/{a['user_id']}/role", json={"role": "viewer"}, headers=hb),
        )
        statuses = sorted([r1.status_code, r2.status_code])
        # the loser is either refused by the last-admin rule (409) or has already
        # lost admin rights by the time its permission check runs (403)
        assert statuses[0] == 200 and statuses[1] in (403, 409), (r1.text, r2.text)
        admins = await _count(factory, UserORM, UserORM.organization_id == a["organization_id"],
                              UserORM.role == "admin", UserORM.is_active.is_(True))
        assert admins == 1

    asyncio.run(_with_temp_database(body))


def _bearer(body):
    return {"Authorization": f"Bearer {body['access_token']}"}


def test_concurrent_key_creation_cannot_exceed_active_limit(monkeypatch):
    from app.core.config import settings
    from app.models.api_key import ApiKeyORM

    monkeypatch.setattr(settings, "API_KEY_MAX_ACTIVE_TEST", 3)

    async def body(client, factory):
        owner = (await _signup(client, "Key Cap", "owner@key-cap.example.com")).json()
        results = await asyncio.gather(*[
            client.post("/api-keys", json={"name": f"k{i}", "environment": "test", "scopes": ["tickets:read"]},
                        headers=_bearer(owner))
            for i in range(CONCURRENCY)
        ])
        codes = sorted(r.status_code for r in results)
        assert codes.count(201) == 3 and codes.count(409) == CONCURRENCY - 3, codes
        assert await _count(factory, ApiKeyORM, ApiKeyORM.organization_id == owner["organization_id"]) == 3

    asyncio.run(_with_temp_database(body))


def test_concurrent_rotation_of_one_key_issues_one_replacement():
    from app.models.api_key import ApiKeyORM

    async def body(client, factory):
        owner = (await _signup(client, "Key Rotate", "owner@key-rotate.example.com")).json()
        key = (await client.post("/api-keys", json={"name": "k", "scopes": ["tickets:read"]},
                                 headers=_bearer(owner))).json()
        results = await asyncio.gather(*[
            client.post(f"/api-keys/{key['id']}/rotate", headers=_bearer(owner)) for _ in range(CONCURRENCY)
        ])
        codes = sorted(r.status_code for r in results)
        assert codes.count(201) == 1 and codes.count(409) == CONCURRENCY - 1, codes
        assert await _count(factory, ApiKeyORM, ApiKeyORM.rotated_from_key_id == key["id"]) == 1

    asyncio.run(_with_temp_database(body))


# ── Knowledge ingestion jobs (doc 13) ────────────────────────────────────────

def _queued_dispatch(monkeypatch):
    """Pretend a Celery broker accepted each job, so jobs stay queued."""
    sent = []
    monkeypatch.setattr("app.services.knowledge_service.dispatch",
                        lambda job_id, countdown=None: sent.append(job_id) or True)
    return sent


async def _upload(client, owner, content: bytes, name="doc.txt"):
    r = await client.post("/knowledge/documents/upload", files={"file": (name, content, "text/plain")},
                          headers=_bearer(owner))
    assert r.status_code == 201, r.text
    return r.json()


def test_concurrent_ingest_requests_create_one_job(monkeypatch):
    from app.models.knowledge import KnowledgeIngestionJobORM

    sent = _queued_dispatch(monkeypatch)

    async def body(client, factory):
        owner = (await _signup(client, "KB Jobs", "owner@kb-jobs.example.com")).json()
        doc = await _upload(client, owner, b"Concurrent ingestion on PostgreSQL.")
        results = await asyncio.gather(*[
            client.post(f"/knowledge/documents/{doc['id']}/ingest", headers=_bearer(owner))
            for _ in range(CONCURRENCY)
        ])
        assert all(r.status_code == 200 for r in results), [r.text for r in results]
        assert len({r.json()["job_id"] for r in results}) == 1
        assert await _count(factory, KnowledgeIngestionJobORM,
                            KnowledgeIngestionJobORM.document_id == doc["id"]) == 1
        assert len(sent) == 1  # one Celery message

    asyncio.run(_with_temp_database(body))


def test_concurrent_replacements_accept_one_version(monkeypatch):
    from app.models.knowledge import KnowledgeDocumentVersionORM

    _queued_dispatch(monkeypatch)

    async def body(client, factory):
        owner = (await _signup(client, "KB Versions", "owner@kb-versions.example.com")).json()
        doc = await _upload(client, owner, b"Version one on PostgreSQL.")
        results = await asyncio.gather(*[
            client.post(f"/knowledge/documents/{doc['id']}/versions",
                        files={"file": (f"v{i}.txt", f"Replacement number {i}".encode(), "text/plain")},
                        headers=_bearer(owner))
            for i in range(CONCURRENCY)
        ])
        codes = sorted(r.status_code for r in results)
        assert codes.count(202) == 1 and codes.count(409) == CONCURRENCY - 1, codes
        assert await _count(factory, KnowledgeDocumentVersionORM,
                            KnowledgeDocumentVersionORM.document_id == doc["id"]) == 2

    asyncio.run(_with_temp_database(body))


def test_concurrent_workers_run_a_job_once(monkeypatch):
    from app.services import knowledge_service as ks

    _queued_dispatch(monkeypatch)

    async def body(client, factory):
        owner = (await _signup(client, "KB Workers", "owner@kb-workers.example.com")).json()
        doc = await _upload(client, owner, b"Two workers, one job.")
        job_id = (await client.post(f"/knowledge/documents/{doc['id']}/ingest", headers=_bearer(owner))).json()["job_id"]

        async def worker():
            async with factory() as db:
                return await ks.run_ingestion_job(db, job_id)

        outcomes = await asyncio.gather(*[worker() for _ in range(4)])
        assert sorted(o.status for o in outcomes) == ["completed", "skipped", "skipped", "skipped"]

    asyncio.run(_with_temp_database(body))


# ── Tickets (doc 14) ─────────────────────────────────────────────────────────

async def _ticket(client, owner, **body):
    r = await client.post("/tickets", json={"title": "Race", "message": "m", **body}, headers=_bearer(owner))
    assert r.status_code == 201, r.text
    return r.json()


def test_concurrent_ticket_changes_lose_no_update():
    """Status and priority changes race on one ticket: row locks serialise them,
    so both end up applied and each is recorded exactly once."""
    from app.models.ticket import TicketEventORM, TicketORM

    async def body(client, factory):
        owner = (await _signup(client, "Ticket Race", "owner@ticket-race.example.com")).json()
        t = await _ticket(client, owner)
        h = _bearer(owner)
        results = await asyncio.gather(*[
            client.patch(f"/tickets/{t['id']}", json=({"status": "resolved"} if i % 2 else {"priority": "high"}),
                         headers=h)
            for i in range(CONCURRENCY)
        ])
        assert [r.status_code for r in results] == [200] * CONCURRENCY, [r.text for r in results]
        async with factory() as db:
            row = await db.get(TicketORM, t["id"])
        assert (row.status, row.priority) == ("resolved", "high")
        assert row.resolved_at is not None
        for event_type in ("ticket_resolved", "priority_changed"):
            assert await _count(factory, TicketEventORM, TicketEventORM.ticket_id == t["id"],
                                TicketEventORM.event_type == event_type) == 1, event_type

    asyncio.run(_with_temp_database(body))


def test_concurrent_conflicting_status_changes_one_wins():
    """close vs. move-to-waiting at the same time: whichever commits first wins,
    the other is either applied after it (valid sequence) or refused with 409."""
    from app.models.ticket import TicketORM

    async def body(client, factory):
        owner = (await _signup(client, "Status Race", "owner@status-race.example.com")).json()
        t = await _ticket(client, owner)
        h = _bearer(owner)
        close, wait = await asyncio.gather(
            client.post(f"/tickets/{t['id']}/close", headers=h),
            client.patch(f"/tickets/{t['id']}", json={"status": "waiting_on_customer"}, headers=h),
        )
        async with factory() as db:
            row = await db.get(TicketORM, t["id"])
        assert close.status_code == 200
        if wait.status_code == 409:      # close committed first; closed → waiting is refused
            assert wait.json()["detail"]["code"] == "invalid_status_transition"
        else:                            # waiting committed first, then closed
            assert wait.status_code == 200
        assert row.status == "closed" and row.closed_at is not None

    asyncio.run(_with_temp_database(body))


def test_concurrent_creates_at_limit_minus_one_exactly_one_succeeds():
    from app.models.org import OrganizationSettingsORM
    from app.models.ticket import TicketORM
    from app.models.usage import UsageRecordORM

    async def body(client, factory):
        owner = (await _signup(client, "Quota Race", "owner@quota-race.example.com")).json()
        org_id = owner["organization_id"]
        async with factory() as db:
            row = (await db.execute(select(OrganizationSettingsORM).where(
                OrganizationSettingsORM.organization_id == org_id))).scalar_one()
            row.monthly_ticket_limit = 3
            await db.commit()
        for _ in range(2):
            await _ticket(client, owner)
        results = await asyncio.gather(*[
            client.post("/tickets", json={"title": f"t{i}", "message": "m"}, headers=_bearer(owner))
            for i in range(CONCURRENCY)
        ])
        codes = sorted(r.status_code for r in results)
        assert codes == [201] + [402] * (CONCURRENCY - 1), codes
        assert await _count(factory, TicketORM, TicketORM.organization_id == org_id) == 3
        async with factory() as db:
            usage = (await db.execute(select(UsageRecordORM).where(
                UsageRecordORM.organization_id == org_id))).scalar_one()
        assert usage.tickets_created == 3
        # Doc 16: one billable ledger row per counted ticket, none for the refused ones.
        from app.models.usage import UsageEventORM
        assert await _count(factory, UsageEventORM, UsageEventORM.organization_id == org_id,
                            UsageEventORM.event_type == "ticket_created", UsageEventORM.billable.is_(True)) == 3

    asyncio.run(_with_temp_database(body))


def test_concurrent_identical_idempotency_keys_create_one_ticket():
    """Production (portal, serialised by the usage lock) and test environment
    (/v1 test key, no usage lock: the unique index decides)."""
    from app.models.ticket import TicketORM

    async def body(client, factory):
        owner = (await _signup(client, "Idem Race", "owner@idem-race.example.com")).json()
        org_id = owner["organization_id"]
        h = {**_bearer(owner), "Idempotency-Key": "same-key"}
        results = await asyncio.gather(*[
            client.post("/tickets", json={"title": "t", "message": "m"}, headers=h) for _ in range(CONCURRENCY)
        ])
        codes = sorted(r.status_code for r in results)
        assert codes == [200] * (CONCURRENCY - 1) + [201], [r.text for r in results]
        assert len({r.json()["id"] for r in results}) == 1

        key = (await client.post("/api-keys", json={"name": "t", "environment": "test", "scopes": ["tickets:write"]},
                                 headers=_bearer(owner))).json()["key"]
        kh = {"X-API-Key": key, "Idempotency-Key": "same-key"}
        results = await asyncio.gather(*[
            client.post("/v1/tickets", json={"title": "t", "message": "m"}, headers=kh) for _ in range(CONCURRENCY)
        ])
        codes = sorted(r.status_code for r in results)
        assert codes.count(201) == 1 and codes.count(200) == CONCURRENCY - 1, [r.text for r in results]
        assert len({r.json()["id"] for r in results}) == 1
        assert await _count(factory, TicketORM, TicketORM.organization_id == org_id) == 2

    asyncio.run(_with_temp_database(body))


# ── Customers (doc 15) ───────────────────────────────────────────────────────

async def _live_key(client, owner, scopes=("customers:read", "customers:write", "tickets:write")):
    r = await client.post("/api-keys", json={"name": "c", "environment": "production", "scopes": list(scopes)},
                          headers=_bearer(owner))
    assert r.status_code == 201, r.text
    return r.json()["key"]


def test_concurrent_customer_upserts_create_one_customer():
    """N parallel /v1 upserts and /v1 ticket creates for one email (different casing):
    INSERT … ON CONFLICT DO NOTHING + re-select → exactly one customer."""
    from app.models.customer import CustomerORM
    from app.models.ticket import TicketORM

    async def body(client, factory):
        owner = (await _signup(client, "Cust Race", "owner@cust-race.example.com")).json()
        org_id = owner["organization_id"]
        key = await _live_key(client, owner)
        h = {"X-API-Key": key}
        results = await asyncio.gather(*[
            client.post("/v1/customers", json={"email": f"{'RACE' if i % 2 else 'race'}@Example.com"}, headers=h)
            for i in range(CONCURRENCY)
        ])
        codes = sorted(r.status_code for r in results)
        assert codes == [200] * (CONCURRENCY - 1) + [201], [r.text for r in results]
        assert len({r.json()["id"] for r in results}) == 1

        tickets = await asyncio.gather(*[
            client.post("/v1/tickets", json={"title": f"t{i}", "message": "m",
                                             "customer": {"email": "Ticket.Race@example.com"}}, headers=h)
            for i in range(CONCURRENCY)
        ])
        assert [r.status_code for r in tickets] == [201] * CONCURRENCY, [r.text for r in tickets]
        assert len({r.json()["customer_id"] for r in tickets}) == 1
        assert await _count(factory, CustomerORM, CustomerORM.organization_id == org_id) == 2
        assert await _count(factory, TicketORM, TicketORM.organization_id == org_id) == CONCURRENCY
        # The first /v1 calls of the period race to create the usage row; the atomic
        # increment keeps every request counted (doc 15, usage_service fix).
        from app.models.usage import UsageRecordORM
        async with factory() as db:
            usage = (await db.execute(select(UsageRecordORM).where(UsageRecordORM.organization_id == org_id))).scalar_one()
        assert usage.api_requests == 2 * CONCURRENCY

    asyncio.run(_with_temp_database(body))


def test_concurrent_merge_and_update_stay_consistent():
    """Merge source→target while the source is edited: row locks order them, so either
    the edit lands first and the merge follows, or the merge wins and the edit gets 409."""
    from app.models.customer import CustomerORM
    from app.models.ticket import TicketORM

    async def body(client, factory):
        owner = (await _signup(client, "Merge Race", "owner@merge-race.example.com")).json()
        h = _bearer(owner)
        target = (await client.post("/customers", json={"email": "target@x.io"}, headers=h)).json()
        source = (await client.post("/customers", json={"email": "source@x.io"}, headers=h)).json()
        await client.post("/tickets", json={"title": "t", "message": "m", "customer_id": source["id"]}, headers=h)
        merge, edit = await asyncio.gather(
            client.post(f"/customers/{target['id']}/merge", json={"source_customer_id": source["id"]}, headers=h),
            client.patch(f"/customers/{source['id']}", json={"company": "EditCo"}, headers=h),
        )
        assert merge.status_code == 200, merge.text
        assert edit.status_code in (200, 409), edit.text
        if edit.status_code == 409:
            assert edit.json()["detail"]["code"] == "customer_merged"
        async with factory() as db:
            src = await db.get(CustomerORM, source["id"])
            tgt = await db.get(CustomerORM, target["id"])
        assert src.status == "merged" and src.merged_into_id == target["id"]
        # the edit, when it landed first, was carried into the empty target field by the merge
        assert tgt.company == ("EditCo" if edit.status_code == 200 else None)
        assert await _count(factory, TicketORM, TicketORM.customer_id == source["id"]) == 0
        assert await _count(factory, TicketORM, TicketORM.customer_id == target["id"]) == 1

    asyncio.run(_with_temp_database(body))


def test_concurrent_merges_of_one_source_one_wins():
    from app.models.customer import CustomerORM

    async def body(client, factory):
        owner = (await _signup(client, "Merge Twice", "owner@merge-twice.example.com")).json()
        h = _bearer(owner)
        ids = [(await client.post("/customers", json={"email": f"c{i}@x.io"}, headers=h)).json()["id"] for i in range(3)]
        source, a, b = ids
        r1, r2 = await asyncio.gather(
            client.post(f"/customers/{a}/merge", json={"source_customer_id": source}, headers=h),
            client.post(f"/customers/{b}/merge", json={"source_customer_id": source}, headers=h),
        )
        assert sorted((r1.status_code, r2.status_code)) == [200, 409], (r1.text, r2.text)
        async with factory() as db:
            src = await db.get(CustomerORM, source)
        winner = a if r1.status_code == 200 else b
        assert src.status == "merged" and src.merged_into_id == winner

    asyncio.run(_with_temp_database(body))


# ── Usage records (doc 16) ───────────────────────────────────────────────────


def test_parallel_first_of_month_writes_create_one_row_with_exact_totals():
    """N sessions write the first usage of a period at once: one row, no error, exact counters."""
    from app.models.usage import UsageEventORM, UsageRecordORM
    from app.services import usage_service

    async def body(client, factory):
        org_id = (await _signup(client, "Usage Race", "owner@usage-race.example.com")).json()["organization_id"]
        async with factory() as db:
            await usage_service.ensure_seed_prices(db)
            await db.commit()

        async def one(i):
            async with factory() as db:
                await usage_service.record_ticket_created(db, org_id, f"TKT-RACE-{i}", "production")
                await usage_service.record_ai_run(db, organization_id=org_id, ai_run_id=f"AIR-RACE-{i}",
                                                  model="gemini-1.5-flash", prompt_tokens=1000 + i,
                                                  completion_tokens=500)
                await db.commit()

        await asyncio.gather(*[one(i) for i in range(CONCURRENCY)])
        assert await _count(factory, UsageRecordORM, UsageRecordORM.organization_id == org_id) == 1
        async with factory() as db:
            rec = (await db.execute(select(UsageRecordORM).where(UsageRecordORM.organization_id == org_id))).scalar_one()
        assert rec.tickets_created == CONCURRENCY
        assert rec.ai_runs_executed == CONCURRENCY
        assert rec.llm_prompt_tokens == sum(1000 + i for i in range(CONCURRENCY))
        assert rec.llm_completion_tokens == 500 * CONCURRENCY
        assert str(rec.llm_cost_usd) == str(sum(usage_service.estimate_cost(1000 + i, 500, "gemini-1.5-flash")
                                                for i in range(CONCURRENCY)))
        assert await _count(factory, UsageEventORM, UsageEventORM.organization_id == org_id) == 2 * CONCURRENCY

    asyncio.run(_with_temp_database(body))


def test_parallel_increments_on_existing_row_are_exact():
    from app.models.usage import UsageRecordORM
    from app.services import usage_service

    async def body(client, factory):
        org_id = (await _signup(client, "Usage Inc", "owner@usage-inc.example.com")).json()["organization_id"]
        async with factory() as db:
            await usage_service.record_ticket_created(db, org_id, "TKT-FIRST", "production")
            await db.commit()

        async def many(i):
            for j in range(5):
                async with factory() as db:
                    await usage_service.record_ticket_created(db, org_id, f"TKT-{i}-{j}", "production")
                    await db.commit()

        await asyncio.gather(*[many(i) for i in range(CONCURRENCY)])
        async with factory() as db:
            rec = (await db.execute(select(UsageRecordORM).where(UsageRecordORM.organization_id == org_id))).scalar_one()
        assert rec.tickets_created == 1 + 5 * CONCURRENCY

    asyncio.run(_with_temp_database(body))


def test_duplicate_ledger_events_in_parallel_count_once():
    """The same AI run / ticket recorded by N workers at once (retries) counts exactly once."""
    from app.models.usage import UsageEventORM, UsageRecordORM
    from app.services import usage_service

    async def body(client, factory):
        org_id = (await _signup(client, "Usage Dup", "owner@usage-dup.example.com")).json()["organization_id"]

        async def one(_):
            async with factory() as db:
                out = await usage_service.record_ai_run(db, organization_id=org_id, ai_run_id="AIR-SAME",
                                                        model="unknown-model", prompt_tokens=10, completion_tokens=5)
                counted = await usage_service.record_ticket_created(db, org_id, "TKT-SAME", "production")
                await db.commit()
                return out["counted"], counted

        results = await asyncio.gather(*[one(i) for i in range(CONCURRENCY)])
        assert sum(a for a, _ in results) == 1 and sum(t for _, t in results) == 1
        async with factory() as db:
            rec = (await db.execute(select(UsageRecordORM).where(UsageRecordORM.organization_id == org_id))).scalar_one()
        assert (rec.ai_runs_executed, rec.llm_prompt_tokens, rec.tickets_created) == (1, 10, 1)
        assert await _count(factory, UsageEventORM, UsageEventORM.organization_id == org_id) == 2

    asyncio.run(_with_temp_database(body))


# ── Webhooks (doc 17) ────────────────────────────────────────────────────────

def test_concurrent_workers_claiming_one_delivery_send_once(webhook_sandbox):
    """N copies of the delivery task race on one delivery: the conditional
    pending→delivering UPDATE lets exactly one of them send."""
    import httpx

    from app.models.webhook import WebhookDeliveryORM, WebhookEndpointORM
    from app.services import webhook_service as ws

    async def slow_ok(request):
        await asyncio.sleep(0.2)
        return httpx.Response(200)
    webhook_sandbox.handler = slow_ok

    async def body(client, factory):
        owner = (await _signup(client, "Hook Race", "owner@hook-race.example.com")).json()
        r = await client.post("/webhooks/endpoints", json={
            "url": "https://hooks.example.com/race", "events": ["ticket.created"]}, headers=_bearer(owner))
        assert r.status_code == 201, r.text
        await _ticket(client, owner)
        async with factory() as db:
            delivery_id = (await db.execute(select(WebhookDeliveryORM.id))).scalar_one()

        async def worker():
            async with factory() as db:
                return await ws.deliver_webhook(db, delivery_id)
        results = await asyncio.gather(*[worker() for _ in range(CONCURRENCY)])
        assert sorted(results) == ["delivered"] + ["skipped"] * (CONCURRENCY - 1), results
        assert len(webhook_sandbox.requests) == 1
        async with factory() as db:
            d = (await db.execute(select(WebhookDeliveryORM))).scalar_one()
            assert d.status == "delivered" and d.attempts == 1
            ep = (await db.execute(select(WebhookEndpointORM))).scalar_one()
            assert ep.last_success_at is not None

    asyncio.run(_with_temp_database(body))


def test_concurrent_endpoint_creates_cannot_exceed_limit():
    from app.core import webhook_policy as wp
    from app.models.webhook import WebhookEndpointORM

    async def body(client, factory):
        owner = (await _signup(client, "Hook Cap", "owner@hook-cap.example.com")).json()
        for i in range(wp.MAX_ENDPOINTS - 2):
            r = await client.post("/webhooks/endpoints", json={
                "url": f"https://h{i}.example.com/x", "events": ["ticket.created"]}, headers=_bearer(owner))
            assert r.status_code == 201, r.text
        results = await asyncio.gather(*[
            client.post("/webhooks/endpoints", json={
                "url": f"https://p{i}.example.com/x", "events": ["ticket.created"]}, headers=_bearer(owner))
            for i in range(CONCURRENCY)
        ])
        codes = sorted(r.status_code for r in results)
        assert codes.count(201) == 2 and codes.count(409) == CONCURRENCY - 2, codes
        assert await _count(factory, WebhookEndpointORM,
                            WebhookEndpointORM.organization_id == owner["organization_id"]) == wp.MAX_ENDPOINTS

    asyncio.run(_with_temp_database(body))


# ── Team management (doc 18) ─────────────────────────────────────────────────

def _capture_invites(monkeypatch) -> list:
    sent: list = []
    monkeypatch.setattr("app.api.invitations.send_invitation_email", lambda **kw: sent.append(kw) or True)
    monkeypatch.setattr("app.api.invitations.is_email_configured", lambda: True)
    return sent


def test_concurrent_revoke_and_accept_one_outcome(monkeypatch):
    """Revoke is a conditional UPDATE: it never overwrites an acceptance that won."""
    from app.models.invitation import InvitationORM
    from app.models.org import UserORM

    sent = _capture_invites(monkeypatch)

    async def body(client, factory):
        for round_ in range(CONCURRENCY):
            owner = (await _signup(client, f"Revoke Race {round_}", f"o{round_}@revoke-race.example.com")).json()
            email = f"m{round_}@revoke-race.example.com"
            inv = (await client.post("/invitations", json={"email": email}, headers=_bearer(owner))).json()
            token = sent[-1]["plain_token"]
            rev, acc = await asyncio.gather(
                client.delete(f"/invitations/{inv['id']}", headers=_bearer(owner)),
                client.post("/invitations/accept", json={"token": token, "name": "M", "password": STRONG}),
            )
            async with factory() as db:
                row = (await db.execute(select(InvitationORM).where(InvitationORM.id == inv["id"]))).scalar_one()
            users = await _count(factory, UserORM, UserORM.email == email)
            if rev.status_code == 204:
                assert acc.status_code == 400 and row.status == "revoked" and users == 0, (rev.text, acc.text)
            else:
                assert rev.status_code == 409 and rev.json()["detail"]["code"] == "invitation_already_accepted"
                assert acc.status_code == 200 and row.status == "accepted" and users == 1
                assert rev.json()["detail"]["accepted_user_id"] == row.accepted_user_id

    asyncio.run(_with_temp_database(body))


def test_concurrent_invites_cannot_exceed_seat_limit(monkeypatch):
    from app.models.invitation import InvitationORM

    _capture_invites(monkeypatch)

    async def body(client, factory):
        owner = (await _signup(client, "Seat Race", "owner@seat-race.example.com")).json()
        results = await asyncio.gather(*[
            client.post("/invitations", json={"email": f"s{i}@seat-race.example.com"}, headers=_bearer(owner))
            for i in range(CONCURRENCY)
        ])
        codes = sorted(r.status_code for r in results)
        assert codes == [201] * 4 + [409] * (CONCURRENCY - 4), codes  # starter: 5 seats, owner holds 1
        assert all(r.json()["detail"]["code"] == "seat_limit_reached" for r in results if r.status_code == 409)
        assert await _count(factory, InvitationORM, InvitationORM.status == "pending") == 4

    asyncio.run(_with_temp_database(body))


def test_concurrent_accepts_at_seat_limit(monkeypatch):
    """Reservations made under a higher limit: once the owner lowers it, parallel accepts
    fill exactly the remaining member seats."""
    from app.models.org import UserORM

    sent = _capture_invites(monkeypatch)

    async def body(client, factory):
        owner = (await _signup(client, "Accept Race", "owner@accept-race.example.com")).json()
        tokens = []
        for i in range(4):
            r = await client.post("/invitations", json={"email": f"a{i}@accept-race.example.com"},
                                  headers=_bearer(owner))
            assert r.status_code == 201, r.text
            tokens.append(sent[-1]["plain_token"])
        r = await client.patch("/settings/plan", json={"max_members": 2}, headers=_bearer(owner))
        assert r.status_code == 200, r.text
        results = await asyncio.gather(*[
            client.post("/invitations/accept", json={"token": t, "name": "A", "password": STRONG}) for t in tokens
        ])
        codes = sorted(r.status_code for r in results)
        assert codes == [200, 409, 409, 409], codes
        members = await _count(factory, UserORM, UserORM.organization_id == owner["organization_id"],
                               UserORM.is_active.is_(True))
        assert members == 2

    asyncio.run(_with_temp_database(body))


def test_concurrent_transfer_and_demotion_keep_owner_an_admin(monkeypatch):
    """Owner transfers to B while another admin's demotion of B is in flight (and the owner
    demotes B in parallel): the organization lock serialises them, so the owner is always an
    active admin."""
    from app.models.org import OrganizationORM, UserORM

    sent = _capture_invites(monkeypatch)

    async def body(client, factory):
        for round_ in range(4):
            owner = (await _signup(client, f"Transfer Race {round_}", f"o{round_}@transfer-race.example.com")).json()
            r = await client.post("/invitations", json={"email": f"b{round_}@transfer-race.example.com",
                                                        "role": "admin"}, headers=_bearer(owner))
            assert r.status_code == 201, r.text
            b = (await client.post("/invitations/accept", json={
                "token": sent[-1]["plain_token"], "name": "B", "password": STRONG})).json()
            transfer, demote = await asyncio.gather(
                client.post("/organizations/current/transfer-ownership",
                            json={"new_owner_user_id": b["user_id"], "password": STRONG}, headers=_bearer(owner)),
                client.patch(f"/members/{b['user_id']}/role", json={"role": "viewer"}, headers=_bearer(owner)),
            )
            async with factory() as db:
                org = (await db.execute(select(OrganizationORM).where(
                    OrganizationORM.id == owner["organization_id"]))).scalar_one()
                owner_row = (await db.execute(select(UserORM).where(UserORM.id == org.owner_user_id))).scalar_one()
            assert owner_row.role == "admin" and owner_row.is_active, (transfer.text, demote.text)
            if transfer.status_code == 200:
                assert org.owner_user_id == b["user_id"]
                assert demote.status_code in (403, 409), demote.text  # lost owner rights / owner_protected
            else:
                assert demote.status_code == 200 and transfer.status_code == 422, transfer.text
                assert org.owner_user_id == owner["user_id"]

    asyncio.run(_with_temp_database(body))


# ── Billing, plans and limits (doc 19) ───────────────────────────────────────

async def _cap(client, owner, **limits):
    r = await client.patch("/settings/plan", json=limits, headers=_bearer(owner))
    assert r.status_code == 200, r.text


def test_parallel_v1_requests_at_the_monthly_quota_never_exceed_it(monkeypatch):
    from app.core import usage_policy as up
    from app.core.config import settings
    from app.models.api_request_log import ApiRequestLogORM
    from app.models.usage import UsageRecordORM

    monkeypatch.setattr(settings, "REDIS_URL", None)

    async def body(client, factory):
        owner = (await _signup(client, "Quota Race", "owner@quota-race.example.com")).json()
        await _cap(client, owner, monthly_api_request_limit=5)
        r = await client.post("/api-keys", json={"name": "live", "environment": "production",
                                                  "scopes": ["tickets:read"]}, headers=_bearer(owner))
        key = r.json()["key"]
        results = await asyncio.gather(*[
            client.get("/v1/tickets/TKT-NOPE", headers={"X-API-Key": key}) for _ in range(12)
        ])
        codes = sorted(r.status_code for r in results)
        assert codes == [404] * 5 + [429] * 7, codes
        async with factory() as db:
            used = (await db.execute(select(UsageRecordORM.api_requests).where(
                UsageRecordORM.organization_id == owner["organization_id"],
                UsageRecordORM.period == up.current_period()))).scalar_one()
        assert used == 5
        assert await _count(factory, ApiRequestLogORM, ApiRequestLogORM.billable.is_(True)) == 5

    asyncio.run(_with_temp_database(body))


def test_parallel_uploads_at_the_document_limit_never_exceed_it(monkeypatch):
    from app.models.knowledge import KnowledgeDocumentORM

    _queued_dispatch(monkeypatch)

    async def body(client, factory):
        owner = (await _signup(client, "Docs Race", "owner@docs-race.example.com")).json()
        await _cap(client, owner, max_knowledge_docs=3)
        results = await asyncio.gather(*[
            client.post("/knowledge/documents/upload",
                        files={"file": (f"d{i}.txt", f"Distinct document number {i}".encode(), "text/plain")},
                        headers=_bearer(owner))
            for i in range(CONCURRENCY)
        ])
        codes = sorted(r.status_code for r in results)
        assert codes == [201] * 3 + [402] * (CONCURRENCY - 3), codes
        assert await _count(factory, KnowledgeDocumentORM,
                            KnowledgeDocumentORM.organization_id == owner["organization_id"]) == 3

    asyncio.run(_with_temp_database(body))


def test_parallel_ai_runs_at_the_ai_run_limit_never_exceed_it(monkeypatch):
    from app.core import usage_policy as up
    from app.core.config import settings
    from app.models.ai import AIRunORM
    from app.models.usage import UsageRecordORM
    from app.services import ai_service

    monkeypatch.setattr(settings, "REDIS_URL", None)

    class Graph:
        async def ainvoke(self, state):
            db = state["db"]
            r = await db.get(AIRunORM, state["ai_run_id"])
            r.prompt_tokens, r.completion_tokens, r.status = 10, 5, "completed"
            await db.commit()
    monkeypatch.setattr(ai_service, "agent_graph", Graph())

    async def body(client, factory):
        owner = (await _signup(client, "AI Race", "owner@ai-race.example.com")).json()
        await _cap(client, owner, monthly_ai_run_limit=3)
        # One ticket per request: concurrent runs on one ticket coalesce into one run (doc 24),
        # so the quota race needs separate tickets.
        tickets = [(await client.post("/tickets", json={"title": f"Help {i}", "message": "Broken"},
                                      headers=_bearer(owner))).json() for i in range(CONCURRENCY)]
        results = await asyncio.gather(*[
            client.post(f"/ai/tickets/{t['id']}/run", headers=_bearer(owner)) for t in tickets
        ])
        codes = sorted(r.status_code for r in results)
        assert codes == [200] * 3 + [402] * (CONCURRENCY - 3), codes
        async with factory() as db:
            used = (await db.execute(select(UsageRecordORM.ai_runs_executed).where(
                UsageRecordORM.organization_id == owner["organization_id"],
                UsageRecordORM.period == up.current_period()))).scalar_one()
        assert used == 3
        assert await _count(factory, AIRunORM, AIRunORM.status == "completed") == 3

    asyncio.run(_with_temp_database(body))


def test_same_stripe_event_delivered_twice_in_parallel_is_applied_once(monkeypatch):
    import hashlib
    import hmac
    import json
    import time

    from app.core.config import settings
    from app.models.audit import AuditLogORM
    from app.models.billing import StripeEventORM
    from app.models.org import OrganizationORM

    secret = "whsec_test_only_not_a_real_secret"
    monkeypatch.setattr(settings, "BILLING_MODE", "stripe")
    monkeypatch.setattr(settings, "STRIPE_WEBHOOK_SECRET", secret)
    monkeypatch.setattr(settings, "STRIPE_PRICE_TO_PLAN", "price_pro:pro,price_ent:enterprise")
    monkeypatch.setattr(settings, "STRIPE_SECRET_KEY", "")

    async def body(client, factory):
        owner = (await _signup(client, "Stripe Race", "owner@stripe-race.example.com")).json()
        org_id = owner["organization_id"]
        async with factory() as db:
            org = await db.get(OrganizationORM, org_id)
            org.billing_source, org.stripe_customer_id = "stripe", "cus_race"
            await db.commit()
        event = {"id": "evt_race_1", "type": "customer.subscription.updated", "created": int(time.time()),
                 "data": {"object": {"id": "sub_race", "customer": "cus_race", "status": "active",
                                     "metadata": {"organization_id": org_id},
                                     "items": {"data": [{"price": {"id": "price_ent"}}]}}}}
        payload = json.dumps(event).encode()
        ts = int(time.time())
        sig = hmac.new(secret.encode(), f"{ts}.".encode() + payload, hashlib.sha256).hexdigest()
        headers = {"stripe-signature": f"t={ts},v1={sig}", "content-type": "application/json"}
        results = await asyncio.gather(*[
            client.post("/stripe/webhook", content=payload, headers=headers) for _ in range(CONCURRENCY)
        ])
        assert all(r.status_code == 200 for r in results), [r.text for r in results]
        statuses = sorted(r.json()["status"] for r in results)
        assert statuses == ["duplicate"] * (CONCURRENCY - 1) + ["processed"], statuses
        assert await _count(factory, StripeEventORM, StripeEventORM.event_id == "evt_race_1") == 1
        assert await _count(factory, AuditLogORM, AuditLogORM.organization_id == org_id,
                            AuditLogORM.action == "organization.plan_changed") == 1
        async with factory() as db:
            assert (await db.get(OrganizationORM, org_id)).plan == "enterprise"

    asyncio.run(_with_temp_database(body))


# ── Platform administration (doc 20) ─────────────────────────────────────────

async def _platform_admin(factory, email, role="superadmin"):
    from app.services import platform_admin_service as svc

    async with factory() as db:
        admin = await svc.create_admin(db, email, email.split("@")[0], "Platform-pass-123", role=role)
        return admin.id


def test_parallel_approvals_execute_once():
    """Two other superadmins approve the same request at once: one executes it, the other gets
    approval_not_pending; the grant is applied once."""
    from app.core.platform_rbac import PlatformRuleError
    from app.models.platform_admin import PlatformAdminORM, PlatformApprovalORM, PlatformAuditLogORM
    from app.services import platform_admin_service as svc

    async def body(client, factory):
        a = await _platform_admin(factory, "a@relay.ai")
        b = await _platform_admin(factory, "b@relay.ai")
        c = await _platform_admin(factory, "c@relay.ai")
        op = await _platform_admin(factory, "op@relay.ai", role="operator")
        async with factory() as db:
            approval = await svc.request_approval(db, {"admin_id": a}, action="admin.grant_superadmin", payload={},
                                                  target_type="platform_admin", target_id=op, reason="promotion ok")
            await db.commit()
            approval_id = approval.id

        async def approve(who):
            async with factory() as db:
                try:
                    await svc.approve(db, {"admin_id": who}, approval_id)
                    await db.commit()
                    return "executed"
                except PlatformRuleError as exc:
                    await db.rollback()
                    return exc.code

        outcomes = sorted(await asyncio.gather(approve(b), approve(c)))
        assert outcomes == ["approval_not_pending", "executed"], outcomes
        async with factory() as db:
            row = (await db.execute(select(PlatformApprovalORM).where(PlatformApprovalORM.id == approval_id))).scalar_one()
            target = (await db.execute(select(PlatformAdminORM).where(PlatformAdminORM.id == op))).scalar_one()
        assert row.status == "executed" and target.role == "superadmin" and target.token_version == 1
        assert await _count(factory, PlatformAuditLogORM, PlatformAuditLogORM.action == "approval.approved") == 1

    asyncio.run(_with_temp_database(body))


def test_parallel_deactivation_of_the_last_two_superadmins_leaves_one():
    from app.core.platform_rbac import PlatformRuleError
    from app.models.platform_admin import PlatformAdminORM
    from app.services import platform_admin_service as svc

    async def body(client, factory):
        for round_ in range(4):
            a = await _platform_admin(factory, f"a{round_}@relay.ai")
            b = await _platform_admin(factory, f"b{round_}@relay.ai")

            async def deactivate(target_id):
                async with factory() as db:
                    try:
                        target = await svc.get_admin_by_id(db, target_id)
                        await svc.guard_superadmin_removal(db, target)
                        target.is_active = False
                        svc.bump_token_version(target)
                        await db.commit()
                        return "ok"
                    except PlatformRuleError as exc:
                        await db.rollback()
                        return exc.code

            outcomes = sorted(await asyncio.gather(deactivate(a), deactivate(b)))
            assert outcomes == ["last_superadmin", "ok"], outcomes
            assert await _count(factory, PlatformAdminORM, PlatformAdminORM.is_active.is_(True),
                                PlatformAdminORM.role == "superadmin") == 1
            async with factory() as db:  # reset for the next round
                await db.execute(PlatformAdminORM.__table__.update().values(is_active=False))
                await db.commit()

    asyncio.run(_with_temp_database(body))


def test_parallel_final_closure_applies_once():
    from app.models.org import OrganizationORM
    from app.models.platform_admin import PlatformAuditLogORM
    from app.models.ticket import TicketORM
    from app.services import organization_lifecycle_service as lifecycle

    async def body(client, factory):
        owner = (await _signup(client, "Closing Race", "o@closing-race.example.com")).json()
        org_id = owner["organization_id"]
        for i in range(3):
            r = await client.post("/tickets", json={"title": f"t{i}", "message": "m"}, headers=_bearer(owner))
            assert r.status_code == 201, r.text
        async with factory() as db:
            await db.execute(OrganizationORM.__table__.update().where(OrganizationORM.id == org_id)
                             .values(status="closing"))
            await db.commit()

        async def finalize():
            async with factory() as db:
                return await lifecycle.finalize_closure(db, org_id, actor_admin_id=None)

        results = await asyncio.gather(*[finalize() for _ in range(4)])
        applied = [r for r in results if not r.get("already_closed")]
        assert len(applied) == 1 and applied[0]["tickets_deleted"] == 3, results
        assert await _count(factory, TicketORM, TicketORM.organization_id == org_id) == 0
        assert await _count(factory, PlatformAuditLogORM,
                            PlatformAuditLogORM.action == "company.closure_finalized") == 1

    asyncio.run(_with_temp_database(body))
