"""Phase P2: AI run lifecycle and worker reliability (docs/recovery/langgraph-all.md §26 P2,
docs/recovery/24-langgraph-p2-run-lifecycle.md).

Fake graphs stand in for the LLM; the broker is replaced by a recorder, so nothing leaves the
process.
"""
import asyncio
from datetime import timedelta

import pytest
from sqlalchemy import select, update

from app.core import usage_policy as up
from app.core.config import settings
from app.models.ai import AIRunORM
from app.models.base import utc_now
from app.models.org import OrganizationORM
from app.models.ticket import TicketEventORM
from app.models.usage import UsageRecordORM
from app.services import ai_run_service, ai_service

PW = "Password123!"


def run(coro):
    return asyncio.run(coro)


def with_session(session_factory, fn):
    async def _r():
        async with session_factory() as db:
            return await fn(db)
    return run(_r())


@pytest.fixture()
def org(client):
    r = client.post("/organizations", json={"org_name": "Runs Co", "admin_email": "owner@runs.example.com",
                                            "admin_name": "Owner", "password": PW})
    assert r.status_code == 201, r.text
    body = r.json()
    body["h"] = {"Authorization": f"Bearer {body['access_token']}"}
    # A monthly AI-run limit, so every queued run holds a reservation we can count.
    assert client.patch("/settings/plan", json={"monthly_ai_run_limit": 50}, headers=body["h"]).status_code == 200
    return body


@pytest.fixture()
def broker(monkeypatch):
    """REDIS_URL set (no inline runs) and a recording dispatcher instead of Celery."""
    sent: list[tuple[str, int | None]] = []
    state = {"up": True}

    def fake_dispatch(run_id, *, countdown=None):
        if not state["up"]:
            return False
        sent.append((run_id, countdown))
        return True

    monkeypatch.setattr(settings, "REDIS_URL", "redis://test-broker:6379/0")
    monkeypatch.setattr(ai_run_service, "dispatch", fake_dispatch)
    return {"sent": sent, "state": state}


class Graph:
    """Completes the run like persist_ai_run (status + attempt CAS) unless told to fail."""

    def __init__(self, error: BaseException | None = None):
        self.calls = 0
        self.error = error

    async def ainvoke(self, state):
        self.calls += 1
        if self.error is not None:
            raise self.error
        db = state["db"]
        result = await db.execute(
            update(AIRunORM).where(AIRunORM.id == state["ai_run_id"], AIRunORM.status == "running",
                                   AIRunORM.attempt == state["run_attempt"])
            .values(status="completed", final_decision="draft_only", lease_expires_at=None)
            .execution_options(synchronize_session=False))
        if result.rowcount != 1:
            await db.rollback()
            raise ai_service.RunNoLongerActive(state["ai_run_id"])
        await db.commit()


def new_ticket(client, org, title="Help") -> str:
    r = client.post("/tickets", json={"title": title, "message": "Broken"}, headers=org["h"])
    assert r.status_code == 201, r.text
    return r.json()["id"]


def enqueue(session_factory, ticket_id, trigger="widget_message", **kw):
    return with_session(session_factory, lambda db: ai_service.run_ai_on_ticket(db, ticket_id, trigger=trigger, **kw))


def process(session_factory, run_id, *, allow_retry=True):
    return with_session(session_factory, lambda db: ai_service.process_ai_run(db, run_id, allow_retry=allow_retry))


def get_run(session_factory, run_id) -> AIRunORM:
    return with_session(session_factory, lambda db: db.get(AIRunORM, run_id))


def runs_of(session_factory, ticket_id) -> list[AIRunORM]:
    async def _q(db):
        return (await db.execute(select(AIRunORM).where(AIRunORM.ticket_id == ticket_id)
                                 .order_by(AIRunORM.created_at))).scalars().all()
    return with_session(session_factory, _q)


def reserved(session_factory, org_id) -> int:
    async def _q(db):
        return (await db.execute(select(UsageRecordORM.ai_runs_executed).where(
            UsageRecordORM.organization_id == org_id, UsageRecordORM.period == up.current_period()))).scalar_one()
    return with_session(session_factory, _q)


def set_run(session_factory, run_id, **values):
    async def _u(db):
        await db.execute(update(AIRunORM).where(AIRunORM.id == run_id).values(**values))
        await db.commit()
    with_session(session_factory, _u)


def skip_events(session_factory, ticket_id) -> list[dict]:
    async def _q(db):
        return (await db.execute(select(TicketEventORM.metadata_json).where(
            TicketEventORM.ticket_id == ticket_id, TicketEventORM.event_type == "ai_skipped"))).scalars().all()
    return with_session(session_factory, _q)


# ── Enqueue: one active run per ticket, caps, broker failures ────────────────────────────────

def test_triggers_on_one_ticket_coalesce_into_one_run(client, session_factory, org, broker):
    tid = new_ticket(client, org)
    outs = [enqueue(session_factory, tid) for _ in range(5)]

    assert len(runs_of(session_factory, tid)) == 1
    assert [o.get("coalesced", False) for o in outs] == [False, True, True, True, True]
    assert len(broker["sent"]) == 1 and reserved(session_factory, org["organization_id"]) == 1

    # While the run is running, a new trigger asks for a rerun instead of a second run.
    run_id = outs[0]["run_id"]
    set_run(session_factory, run_id, status="running", attempt=1)
    assert enqueue(session_factory, tid)["coalesced"] is True
    assert get_run(session_factory, run_id).rerun_requested is True
    assert len(runs_of(session_factory, tid)) == 1


def test_queued_run_records_trigger_requester_and_real_model(client, session_factory, org, broker):
    tid = new_ticket(client, org)
    out = enqueue(session_factory, tid, trigger="manual")
    row = get_run(session_factory, out["run_id"])
    assert out["task_queued"] is True and row.status == "queued"
    assert (row.trigger, row.model_name, row.attempt) == ("manual", settings.LLM_MODEL, 0)
    assert row.available_at is not None and row.quota_period == up.current_period()


def test_automatic_runs_per_ticket_are_capped_per_hour(client, session_factory, org, broker, monkeypatch):
    monkeypatch.setattr(settings, "AI_MAX_AUTO_RUNS_PER_TICKET_PER_HOUR", 2)
    tid = new_ticket(client, org)
    for _ in range(2):
        out = enqueue(session_factory, tid)
        set_run(session_factory, out["run_id"], status="completed")
    out = enqueue(session_factory, tid)
    assert out == {"skipped": True, "reason": "ticket_rate_limited", "ticket_id": tid}
    assert [e["reason"] for e in skip_events(session_factory, tid)] == ["ticket_rate_limited"]
    # Manual runs are not capped.
    assert enqueue(session_factory, tid, trigger="manual")["status"] == "queued"


def test_automatic_runs_are_skipped_for_closed_tickets_and_disabled_ai(client, session_factory, org, broker):
    tid = new_ticket(client, org)
    assert client.patch("/settings/ai", json={"ai_enabled": False}, headers=org["h"]).status_code == 200
    assert enqueue(session_factory, tid)["reason"] == "ai_disabled"
    assert client.patch("/settings/ai", json={"ai_enabled": True}, headers=org["h"]).status_code == 200
    assert client.post(f"/tickets/{tid}/close", headers=org["h"]).status_code == 200
    assert enqueue(session_factory, tid)["reason"] == "ticket_closed"
    assert runs_of(session_factory, tid) == [] and reserved(session_factory, org["organization_id"]) == 0


def test_broker_down_leaves_the_run_queued_and_the_dispatcher_resends_it(client, session_factory, org, broker):
    broker["state"]["up"] = False
    tid = new_ticket(client, org)
    out = enqueue(session_factory, tid)
    assert out["status"] == "queued" and out["task_queued"] is False

    broker["state"]["up"] = True
    set_run(session_factory, out["run_id"], available_at=utc_now() - timedelta(minutes=5))
    report = with_session(session_factory, ai_run_service.run_maintenance)
    assert report["dispatched"] == 1 and broker["sent"] == [(out["run_id"], None)]


def test_idempotency_key_replays_the_same_run(client, session_factory, org, monkeypatch):
    monkeypatch.setattr(ai_service, "agent_graph", Graph())
    tid = new_ticket(client, org)
    first = client.post(f"/ai/tickets/{tid}/run", headers={**org["h"], "Idempotency-Key": "run-1"})
    second = client.post(f"/ai/tickets/{tid}/run", headers={**org["h"], "Idempotency-Key": "run-1"})
    assert first.status_code == second.status_code == 200
    assert first.json()["status"] == "completed"
    assert second.json()["run_id"] == first.json()["run_id"] and second.json()["idempotent_replay"] is True
    assert len(runs_of(session_factory, tid)) == 1
    assert get_run(session_factory, first.json()["run_id"]).requested_by_user_id is not None


def test_portal_run_joins_an_active_run(client, session_factory, org, broker):
    tid = new_ticket(client, org)
    queued = enqueue(session_factory, tid)
    r = client.post(f"/ai/tickets/{tid}/run", headers=org["h"])
    assert r.status_code == 200 and r.json()["run_id"] == queued["run_id"] and r.json()["coalesced"] is True


def test_tool_calls_do_not_create_active_runs(client, session_factory, org, broker):
    tid = new_ticket(client, org)
    for _ in range(2):
        assert client.post("/ai/tools/get_ticket/invoke", json={"ticket_id": tid}, headers=org["h"]).status_code == 200
    rows = runs_of(session_factory, tid)
    assert {(r.status, r.trigger) for r in rows} == {("skipped", "tool_api")}
    set_run(session_factory, rows[0].id, created_at=utc_now() - timedelta(hours=1))
    assert with_session(session_factory, ai_run_service.run_maintenance)["dispatched"] == 0


# ── Claim and processing ─────────────────────────────────────────────────────────────────────

def test_a_duplicate_delivery_runs_the_graph_once(client, session_factory, org, broker, monkeypatch):
    graph = Graph()
    monkeypatch.setattr(ai_service, "agent_graph", graph)
    out = enqueue(session_factory, new_ticket(client, org))

    assert process(session_factory, out["run_id"])["status"] == "completed"
    again = process(session_factory, out["run_id"])
    assert again["duplicate_delivery"] is True and graph.calls == 1
    row = get_run(session_factory, out["run_id"])
    assert row.attempt == 1 and row.lease_expires_at is None


def test_claim_sets_attempt_and_lease(client, session_factory, org, broker):
    out = enqueue(session_factory, new_ticket(client, org))
    claim = with_session(session_factory, lambda db: ai_run_service.claim(db, out["run_id"], respect_org_cap=True))
    assert claim.run.status == "running" and claim.run.attempt == 1
    assert claim.run.lease_expires_at > utc_now() + timedelta(seconds=settings.AI_RUN_LEASE_SECONDS - 30)
    second = with_session(session_factory, lambda db: ai_run_service.claim(db, out["run_id"], respect_org_cap=True))
    assert second.run is None and second.reason == "not_queued"


def test_organization_concurrency_cap_defers_the_claim(client, session_factory, org, broker, monkeypatch):
    monkeypatch.setattr(settings, "AI_MAX_CONCURRENT_RUNS_PER_ORG", 1)
    busy = enqueue(session_factory, new_ticket(client, org, "A"))
    set_run(session_factory, busy["run_id"], status="running", attempt=1)
    waiting = enqueue(session_factory, new_ticket(client, org, "B"))
    out = process(session_factory, waiting["run_id"])
    assert out["status"] == "queued" and out["requeue_in"] == ai_run_service.ORG_BUSY_RETRY_SECONDS


def test_retryable_failures_are_retried_then_failed_and_released(client, session_factory, org, broker, monkeypatch):
    monkeypatch.setattr(ai_service, "agent_graph", Graph(error=TimeoutError()))
    out = enqueue(session_factory, new_ticket(client, org))
    org_id = org["organization_id"]

    first = process(session_factory, out["run_id"])
    assert (first["status"], first["retry_in"]) == ("queued", 30) and reserved(session_factory, org_id) == 1
    row = get_run(session_factory, out["run_id"])
    assert (row.attempt, row.error_code) == (1, "ai_timeout")
    assert process(session_factory, out["run_id"])["retry_in"] == 60
    last = process(session_factory, out["run_id"])
    assert last["status"] == "failed" and "retry_in" not in last
    row = get_run(session_factory, out["run_id"])
    assert (row.attempt, row.error_code, row.quota_period) == (3, "ai_timeout", None)
    assert reserved(session_factory, org_id) == 0


def test_permanent_failures_are_not_retried(client, session_factory, org, broker, monkeypatch):
    monkeypatch.setattr(ai_service, "agent_graph", Graph(error=RuntimeError("bad prompt")))
    out = enqueue(session_factory, new_ticket(client, org))
    result = process(session_factory, out["run_id"])
    assert result["status"] == "failed" and "retry_in" not in result
    assert get_run(session_factory, out["run_id"]).attempt == 1
    assert reserved(session_factory, org["organization_id"]) == 0


def test_inline_processing_never_retries(client, session_factory, org, monkeypatch):
    """Without a broker (dev/tests) a failed run fails at once: nobody would re-send it."""
    monkeypatch.setattr(ai_service, "agent_graph", Graph(error=TimeoutError()))
    r = client.post(f"/ai/tickets/{new_ticket(client, org)}/run", headers=org["h"])
    assert r.status_code == 200 and r.json()["status"] == "failed"


def test_finished_attempt_cannot_complete_a_canceled_run(client, session_factory, org, broker, monkeypatch):
    out = enqueue(session_factory, new_ticket(client, org))

    class CanceledMidway(Graph):
        async def ainvoke(self, state):
            async with session_factory() as other:          # the organization is suspended meanwhile
                await other.execute(update(AIRunORM).where(AIRunORM.id == state["ai_run_id"])
                                    .values(status="failed", error="organization_inactive"))
                await other.commit()
            await super().ainvoke(state)

    monkeypatch.setattr(ai_service, "agent_graph", CanceledMidway())
    result = process(session_factory, out["run_id"])
    assert result["status"] == "failed" and result["error"] == "organization_inactive"


# ── Maintenance ──────────────────────────────────────────────────────────────────────────────

def test_expired_leases_are_requeued_then_failed(client, session_factory, org, broker):
    org_id = org["organization_id"]
    retry = enqueue(session_factory, new_ticket(client, org, "A"))
    final = enqueue(session_factory, new_ticket(client, org, "B"))
    expired = utc_now() - timedelta(minutes=1)
    set_run(session_factory, retry["run_id"], status="running", attempt=1, lease_expires_at=expired)
    set_run(session_factory, final["run_id"], status="running", attempt=3, lease_expires_at=expired)
    broker["sent"].clear()

    report = with_session(session_factory, ai_run_service.run_maintenance)

    assert (report["reaped_requeued"], report["reaped_failed"]) == (1, 1)
    assert get_run(session_factory, retry["run_id"]).status == "queued"
    assert (retry["run_id"], None) in broker["sent"]
    failed = get_run(session_factory, final["run_id"])
    assert (failed.status, failed.error_code, failed.quota_period) == ("failed", "lease_expired", None)
    assert reserved(session_factory, org_id) == 1


def test_old_automatic_runs_are_skipped_not_answered(client, session_factory, org, broker):
    tid = new_ticket(client, org)
    out = enqueue(session_factory, tid)
    set_run(session_factory, out["run_id"], created_at=utc_now() - timedelta(seconds=settings.AI_MAX_QUEUE_AGE_SECONDS + 60))
    report = with_session(session_factory, ai_run_service.run_maintenance)
    row = get_run(session_factory, out["run_id"])
    assert report["skipped_backlog"] == 1 and (row.status, row.error_code) == ("skipped", "queue_backlog")
    assert [e["reason"] for e in skip_events(session_factory, tid)] == ["queue_backlog"]
    assert reserved(session_factory, org["organization_id"]) == 0


def test_runs_of_inactive_organizations_stop(client, session_factory, org, broker):
    out = enqueue(session_factory, new_ticket(client, org))
    set_run(session_factory, out["run_id"], status="running", attempt=1,
            lease_expires_at=utc_now() + timedelta(minutes=5))

    async def _suspend(db):
        (await db.get(OrganizationORM, org["organization_id"])).status = "suspended"
        await db.commit()
    with_session(session_factory, _suspend)

    report = with_session(session_factory, ai_run_service.run_maintenance)
    row = get_run(session_factory, out["run_id"])
    assert report["canceled_inactive"] == 1 and (row.status, row.error_code) == ("failed", "org_inactive")


def test_suspension_stops_running_runs_too(client, session_factory, org, broker):
    from app.services import organization_lifecycle_service as lifecycle

    out = enqueue(session_factory, new_ticket(client, org))
    set_run(session_factory, out["run_id"], status="running", attempt=1)

    async def _stop(db):
        result = await lifecycle._stop_background_work(db, org["organization_id"])
        await db.commit()
        return result
    assert with_session(session_factory, _stop)["ai_runs_canceled"] == 1
    assert get_run(session_factory, out["run_id"]).status == "failed"


# ── Celery wiring ────────────────────────────────────────────────────────────────────────────

def test_ai_task_options_and_routing():
    from app.background import tasks
    from app.background.celery_app import celery_app

    task = tasks.process_ai_run_task
    assert celery_app.conf.task_routes["app.background.tasks.process_ai_run_task"] == {"queue": "ai"}
    assert task.acks_late is True and task.reject_on_worker_lost is True
    assert (task.soft_time_limit, task.time_limit) == (settings.AI_RUN_SOFT_TIME_LIMIT_SECONDS,
                                                       settings.AI_RUN_TIME_LIMIT_SECONDS)
    assert not getattr(task, "autoretry_for", ())
    assert settings.AI_RUN_LEASE_SECONDS > settings.AI_RUN_TIME_LIMIT_SECONDS
    assert any(e["task"] == "app.background.tasks.ai_maintenance_task"
               for e in celery_app.conf.beat_schedule.values())


@pytest.mark.parametrize("outcome, expected", [
    ({"retry_in": 30}, [("AIR-1", 30)]),
    ({"requeue_in": 20}, [("AIR-1", 20)]),
    ({"status": "completed"}, []),
])
def test_task_resends_retries_with_a_countdown(monkeypatch, outcome, expected):
    from app.background import tasks

    sent = []
    monkeypatch.setattr(ai_run_service, "dispatch", lambda run_id, countdown=None: sent.append((run_id, countdown)) or True)

    def fake_run_async(coro):
        coro.close()
        return outcome
    monkeypatch.setattr(tasks, "_run_async", fake_run_async)
    assert tasks.process_ai_run_task.run("AIR-1") == outcome
    assert sent == expected
