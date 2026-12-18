"""Usage records business rules (doc 16).

Definitions (what is billable), exact counting from every ticket entry point, AI-run ledger and
pricing, validation, limits (rate limit vs monthly quota), reconciliation, cost visibility,
derived metrics, retention and isolation.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import func, select, text

from app.core import usage_policy as up
from app.core.config import settings
from app.models.api_request_log import ApiRequestLogORM
from app.models.usage import UsageEventORM, UsageRecordORM
from app.services import usage_service
from platform_support import platform_headers, platform_token  # noqa: E402  (doc 20)

PW = "Password123!"


# ── helpers ──────────────────────────────────────────────────────────────────

def H(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def K(key: str) -> dict:
    return {"X-API-Key": key}


def code(resp) -> str | None:
    d = resp.json().get("detail")
    return d.get("code") if isinstance(d, dict) else None


def run(coro):
    return asyncio.run(coro)


def signup(client, org_name: str, email: str) -> dict:
    r = client.post("/organizations", json={
        "org_name": org_name, "admin_email": email, "admin_name": "Owner", "password": PW,
    })
    assert r.status_code == 201, r.text
    return r.json()


@pytest.fixture()
def outbox(monkeypatch):
    sent: list[dict] = []
    monkeypatch.setattr("app.api.invitations.send_invitation_email", lambda **kw: sent.append(kw) or True)
    return sent


def join(client, admin_token, outbox, email, role) -> dict:
    r = client.post("/invitations", json={"email": email, "role": role}, headers=H(admin_token))
    assert r.status_code == 201, r.text
    r = client.post("/invitations/accept", json={"token": outbox[-1]["plain_token"], "name": role.title(), "password": PW})
    assert r.status_code == 200, r.text
    return r.json()


@pytest.fixture()
def org(client, outbox):
    owner = signup(client, "Acme", "owner@acme.example.com")
    dev = join(client, owner["access_token"], outbox, "dev@acme.example.com", "developer")
    viewer = join(client, owner["access_token"], outbox, "viewer@acme.example.com", "viewer")
    return {
        "id": owner["organization_id"],
        "h": H(owner["access_token"]),
        "dev_h": H(dev["access_token"]),
        "viewer_h": H(viewer["access_token"]),
        "dev_id": dev.get("user_id") or dev.get("user", {}).get("id"),
        "viewer_id": viewer.get("user_id") or viewer.get("user", {}).get("id"),
    }


@pytest.fixture()
def other(client):
    owner = signup(client, "Rival", "owner@rival.example.com")
    return {"id": owner["organization_id"], "h": H(owner["access_token"])}


@pytest.fixture(autouse=True)
def _no_ai(monkeypatch):
    async def _noop(db, ticket_id, **_kwargs):
        return {}
    monkeypatch.setattr("app.services.widget_service.run_ai_on_ticket", _noop)


def api_key(client, org, env="production", scopes=("tickets:read", "tickets:write", "customers:read")) -> str:
    r = client.post("/api-keys", json={"name": f"k-{env}", "environment": env, "scopes": list(scopes)},
                    headers=org["h"])
    assert r.status_code == 201, r.text
    return r.json()["key"]


def portal_ticket(client, h):
    r = client.post("/tickets", json={"title": "Help", "message": "Broken"}, headers=h)
    return r


def record(session_factory, org_id, period=None):
    async def _go():
        async with session_factory() as db:
            return await usage_service.read_record(db, org_id, period or up.current_period())
    return run(_go())


def count(session_factory, model, *where):
    async def _go():
        async with session_factory() as db:
            return (await db.execute(select(func.count()).select_from(model).where(*where))).scalar_one()
    return run(_go())


def logs(session_factory, org_id):
    async def _go():
        async with session_factory() as db:
            rows = (await db.execute(
                select(ApiRequestLogORM).where(ApiRequestLogORM.organization_id == org_id)
                .order_by(ApiRequestLogORM.created_at)
            )).scalars().all()
            return [(r.status_code, r.billable, r.environment, r.error_code) for r in rows]
    return run(_go())


def sql(session_factory, statement, **params):
    async def _go():
        async with session_factory() as db:
            await db.execute(text(statement), params)
            await db.commit()
    run(_go())


def seed_prices(session_factory):
    async def _go():
        async with session_factory() as db:
            await usage_service.ensure_seed_prices(db)
            await db.commit()
    run(_go())


# ── Definitions ──────────────────────────────────────────────────────────────

def test_billable_definition_unit():
    assert up.is_billable_request("production", 200)
    assert up.is_billable_request("production", 404)
    assert up.is_billable_request(None, 201)  # legacy rows without environment = production
    assert not up.is_billable_request("production", 429)
    assert not up.is_billable_request("production", 500)
    assert not up.is_billable_request("production", 503)
    assert not up.is_billable_request("test", 200)


def test_v1_requests_billable_only_for_production_non_5xx_non_429(client, org, session_factory, monkeypatch):
    monkeypatch.setattr(settings, "API_KEY_RATE_LIMIT_PRODUCTION_PER_MINUTE", 3)
    live, test = api_key(client, org), api_key(client, org, env="test")
    assert client.post("/v1/tickets", json={"title": "a", "message": "b"}, headers=K(live)).status_code == 201
    assert client.get("/v1/tickets/TKT-NOPE", headers=K(live)).status_code == 404
    assert client.get("/v1/tickets/TKT-NOPE", headers=K(live)).status_code == 404
    assert client.get("/v1/tickets/TKT-NOPE", headers=K(live)).status_code == 429
    assert client.get("/v1/tickets/TKT-NOPE", headers=K(test)).status_code == 404
    before = count(session_factory, ApiRequestLogORM)
    assert client.get("/v1/tickets/TKT-NOPE", headers=K("rk_live_not_a_real_key")).status_code == 401
    assert client.get("/v1/tickets/TKT-NOPE").status_code == 401
    assert count(session_factory, ApiRequestLogORM) == before  # unauthenticated: not attributed

    got = [(s, b, e) for s, b, e, _ in logs(session_factory, org["id"])]
    assert got == [(201, True, "production"), (404, True, "production"), (404, True, "production"),
                   (429, False, "production"), (404, False, "test")]
    assert record(session_factory, org["id"]).api_requests == 3
    summary = client.get("/usage/summary", headers=org["h"]).json()
    assert summary["api_requests"] == 3
    assert summary["test_environment"]["api_requests"] == 1
    assert summary["test_environment"]["billed"] is False


def test_unhandled_v1_error_and_body_validation_are_logged(client, org, session_factory, monkeypatch):
    live = api_key(client, org)

    async def _boom(*a, **kw):
        raise RuntimeError("boom")
    monkeypatch.setattr("app.services.customer_service.list_customers", _boom)
    assert client.get("/v1/customers", headers=K(live)).status_code == 500
    assert client.post("/v1/tickets", json={"message": "no title"}, headers=K(live)).status_code == 422
    rows = logs(session_factory, org["id"])
    assert (500, False, "production", "internal_error") in rows
    assert (422, True, "production", "validation_error") in rows
    assert len(rows) == 2  # exactly one row per request
    assert record(session_factory, org["id"]).api_requests == 1


def test_portal_requests_are_not_api_usage(client, org, session_factory):
    for _ in range(5):
        assert client.get("/tickets", headers=org["h"]).status_code == 200
    assert client.get("/usage/summary", headers=org["h"]).json()["api_requests"] == 0
    assert count(session_factory, UsageRecordORM) == 0


# ── Tickets ──────────────────────────────────────────────────────────────────

@pytest.fixture()
def integration(org, session_factory):
    async def _create():
        async with session_factory() as db:
            from app.services.email_service import store_integration
            return await store_integration(db, org["id"], "gmail", "support@acme.example.com",
                                           {"access_token": "a", "refresh_token": "r", "expires_in": 36000})
    return run(_create())


def ingest(session_factory, integration, provider, msg_id):
    from app.services import email_service

    async def _go():
        async with session_factory() as db:
            integ = await db.get(type(integration), integration.id)
            return await email_service.ingest_inbound_email(
                db, integ, provider=provider, message_id=msg_id, thread_id=f"th-{msg_id}",
                from_email="carol@x.io", from_name="Carol", subject="Hello", body="Body",
            )
    return run(_go())


def test_every_ticket_entry_point_counts_exactly_once(client, org, integration, session_factory):
    live, test = api_key(client, org), api_key(client, org, env="test")
    assert portal_ticket(client, org["h"]).status_code == 201
    body, idem = {"title": "a", "message": "b"}, {"Idempotency-Key": "same-key-1"}
    assert client.post("/v1/tickets", json=body, headers={**K(live), **idem}).status_code == 201
    assert client.post("/v1/tickets", json=body, headers={**K(live), **idem}).status_code == 200  # replay
    wkey = client.post("/settings/widget", json={"name": "Site"}, headers=org["h"]).json()["key"]
    r = client.post("/widget/tickets", json={"name": "V", "email": "v@x.io", "message": "hi"},
                    headers={"X-Widget-Key": wkey})
    assert r.status_code == 201, r.text
    assert ingest(session_factory, integration, "email_gmail", "g1")
    assert ingest(session_factory, integration, "email_outlook", "o1")
    ingest(session_factory, integration, "email_gmail", "g1")  # same message again: no new ticket
    assert client.post("/v1/tickets", json=body, headers=K(test)).status_code == 201

    # Persisted (read in a fresh session): 5 production tickets, the test one not counted.
    assert record(session_factory, org["id"]).tickets_created == 5
    ev = UsageEventORM
    assert count(session_factory, ev, ev.event_type == "ticket_created", ev.billable.is_(True)) == 5
    assert count(session_factory, ev, ev.event_type == "ticket_created", ev.billable.is_(False),
                 ev.environment == "test") == 1
    summary = client.get("/usage/summary", headers=org["h"]).json()
    assert summary["tickets_created"] == 5 and summary["test_environment"]["tickets_created"] == 1


def test_ticket_ledger_row_is_idempotent(session_factory, org):
    async def _go():
        async with session_factory() as db:
            first = await usage_service.record_ticket_created(db, org["id"], "TKT-X", "production")
            again = await usage_service.record_ticket_created(db, org["id"], "TKT-X", "production")
            await db.commit()
            return first, again
    assert run(_go()) == (True, False)
    assert record(session_factory, org["id"]).tickets_created == 1


def test_ticket_limit_402_at_boundary_and_test_tickets_unlimited(client, org):
    assert client.patch("/settings/plan", json={"monthly_ticket_limit": 2}, headers=org["h"]).status_code == 200
    assert portal_ticket(client, org["h"]).status_code == 201
    assert portal_ticket(client, org["h"]).status_code == 201
    r = portal_ticket(client, org["h"])
    assert r.status_code == 402 and code(r) == "ticket_limit_exceeded"
    assert r.json()["detail"]["limit"] == 2 and r.json()["detail"]["current"] == 2
    test = api_key(client, org, env="test")
    for _ in range(3):
        assert client.post("/v1/tickets", json={"title": "a", "message": "b"}, headers=K(test)).status_code == 201


# ── AI runs and pricing ──────────────────────────────────────────────────────

def ai(session_factory, org_id, run_id, model="gemini-1.5-flash", p=1000, c=500, succeeded=True, env="production"):
    async def _go():
        async with session_factory() as db:
            out = await usage_service.record_ai_run(
                db, organization_id=org_id, ai_run_id=run_id, model=model, prompt_tokens=p,
                completion_tokens=c, environment=env, succeeded=succeeded, attempt="a1",
            )
            await db.commit()
            return out
    return run(_go())


def test_ai_run_counted_once_failed_not_billable_unknown_unpriced(client, org, session_factory, caplog):
    seed_prices(session_factory)
    first = ai(session_factory, org["id"], "AIR-1")
    assert first["counted"] and first["cost_usd"] == Decimal("0.000225")
    again = ai(session_factory, org["id"], "AIR-1")
    assert not again["counted"] and again["duplicate"]
    failed = ai(session_factory, org["id"], "AIR-2", succeeded=False)
    assert not failed["counted"]
    ai(session_factory, org["id"], "AIR-T", env="test")
    with caplog.at_level("WARNING"):
        unknown = ai(session_factory, org["id"], "AIR-3", model="mystery-model-9")
        ai(session_factory, org["id"], "AIR-4", model="mystery-model-9")
    assert unknown["cost_usd"] is None and unknown["cost_status"] == "unpriced"
    assert sum("mystery-model-9" in r.message for r in caplog.records) == 1  # once per model per period

    rec = record(session_factory, org["id"])
    assert rec.ai_runs_executed == 3            # AIR-1, AIR-3, AIR-4
    assert rec.llm_prompt_tokens == 3000
    assert rec.llm_cost_usd == Decimal("0.000225")  # unknown model adds tokens, never a default price
    ev = UsageEventORM
    assert count(session_factory, ev, ev.event_type == "ai_run_failed", ev.billable.is_(False),
                 ev.prompt_tokens == 1000) == 1
    s = client.get("/usage/summary", headers=org["h"]).json()
    assert s["unpriced_runs"] == 2 and s["llm_cost_usd"] == pytest.approx(0.000225)
    assert s["test_environment"]["ai_runs_executed"] == 1
    costs = client.get("/usage/ai-costs?months=1", headers=org["h"]).json()
    assert {c["model"]: c["unpriced_runs"] for c in costs} == {"gemini-1.5-flash": 0, "mystery-model-9": 2}


def test_price_by_effective_date(session_factory):
    seed_prices(session_factory)

    async def _go():
        async with session_factory() as db:
            await usage_service.add_price(db, model="gemini-1.5-flash", input_per_1m="1.0", output_per_1m="2.0",
                                          effective_from=datetime(2026, 9, 1), source="test", created_by="t")
            await db.commit()
            old = await usage_service.price_for(db, "gemini-1.5-flash", datetime(2026, 7, 1))
            new = await usage_service.price_for(db, "models/gemini-1.5-flash", datetime(2026, 10, 1))
            none = await usage_service.price_for(db, "gemini-1.5-flash", datetime(2026, 5, 1))
            return old.input_per_1m, new.input_per_1m, none
    old, new, none = run(_go())
    assert old == Decimal("0.075") and new == Decimal("1.0") and none is None
    assert usage_service.compute_cost(1_000_000, 1_000_000, "0.075", "0.3") == Decimal("0.375000")


def test_process_ai_run_commits_usage(client, org, session_factory, monkeypatch):
    """U15: the AI-run usage write used to be flushed and then rolled back."""
    from app.models.ai import AIRunORM
    from app.services import ai_service

    seed_prices(session_factory)
    t = portal_ticket(client, org["h"]).json()

    def make_run(run_id):
        async def _go():
            async with session_factory() as db:
                # queued: process_ai_run claims it (doc 24)
                db.add(AIRunORM(id=run_id, ticket_id=t["id"], organization_id=org["id"], status="queued",
                                model_name="gemini-1.5-flash"))
                await db.commit()
        run(_go())

    class Graph:
        fail = False

        async def ainvoke(self, state):
            db = state["db"]
            r = await db.get(AIRunORM, state["ai_run_id"])
            r.prompt_tokens, r.completion_tokens = 200, 100
            await db.commit()
            if self.fail:
                raise RuntimeError("model error")
            r.status = "completed"
            await db.commit()

    graph = Graph()
    monkeypatch.setattr(ai_service, "agent_graph", graph)

    def process(run_id):
        async def _go():
            async with session_factory() as db:
                return await ai_service.process_ai_run(db, run_id)
        return run(_go())

    make_run("AIR-OK")
    assert process("AIR-OK")["status"] == "completed"
    graph.fail = True
    make_run("AIR-BAD")
    assert process("AIR-BAD")["status"] == "failed"

    rec = record(session_factory, org["id"])
    assert rec.ai_runs_executed == 1 and rec.llm_prompt_tokens == 200
    ev = UsageEventORM
    assert count(session_factory, ev, ev.event_type == "ai_run_failed", ev.resource_id == "AIR-BAD",
                 ev.billable.is_(False), ev.prompt_tokens == 200) == 1


# ── Validation ───────────────────────────────────────────────────────────────

@pytest.mark.parametrize("bad", [-1, 1.5, True, "3", None])
def test_negative_or_non_integer_counts_rejected(bad):
    with pytest.raises(ValueError):
        up.check_count(bad)


def test_negative_increments_and_tokens_rejected(session_factory, org):
    async def _go():
        async with session_factory() as db:
            with pytest.raises(ValueError):
                await usage_service._bump(db, org["id"], up.current_period(), tickets_created=-1)
            with pytest.raises(ValueError):
                await usage_service._bump(db, org["id"], up.current_period(), cost=Decimal("-0.1"))
            with pytest.raises(ValueError):
                await usage_service.record_ai_run(db, organization_id=org["id"], ai_run_id="X", model="m",
                                                  prompt_tokens=-5)
    run(_go())


@pytest.mark.parametrize("path,expected", [
    ("/usage/summary?period=2026-13", "invalid_period"),
    ("/usage/summary?period=26-01", "invalid_period"),
    ("/usage/summary?period=abc", "invalid_period"),
    ("/usage/limits?period=2026-00", "invalid_period"),
    ("/usage/history?months=0", "invalid_months"),
    ("/usage/history?months=25", "invalid_months"),
    ("/usage/history?months=-3", "invalid_months"),
    ("/usage/history?months=40000000", "invalid_months"),
    ("/usage/ai-costs?months=0", "invalid_months"),
    ("/usage/history?months=x", "validation_error"),
])
def test_period_and_months_validation(client, org, path, expected):
    r = client.get(path, headers=org["h"])
    assert r.status_code == 422 and code(r) == expected, r.text


def test_future_period_rejected(client, org):
    future = up.shift_period(up.current_period(), 1)
    r = client.get(f"/usage/summary?period={future}", headers=org["h"])
    assert r.status_code == 422 and code(r) == "invalid_period"


def test_get_endpoints_create_no_rows(client, org, session_factory):
    for path in ("/usage/summary", "/usage/limits", "/usage/history?months=24", "/usage/ai-costs",
                 "/dashboard/summary", "/settings/plan",
                 f"/usage/summary?period={up.shift_period(up.current_period(), -3)}"):
        assert client.get(path, headers=org["h"]).status_code == 200, path
    assert count(session_factory, UsageRecordORM) == 0
    history = client.get("/usage/history?months=3", headers=org["h"]).json()
    assert [h["period"] for h in history] == up.periods_back(3) and all(h["tickets_created"] == 0 for h in history)


# ── Limits ───────────────────────────────────────────────────────────────────

def test_limits_report_separates_rate_limit_from_monthly_quota(client, org):
    data = client.get("/usage/limits", headers=org["h"]).json()
    items = {i["metric"]: i for i in data["items"]}
    assert items["api_rate_limit"]["unit"] == "requests_per_minute" and items["api_rate_limit"]["used"] is None
    assert items["api_requests"]["unit"] == "requests_per_month" and items["api_requests"]["limit"] is None
    assert data["limits"]["monthly_api_request_limit"] is None
    assert data["remaining"]["api_requests"] is None  # unlimited; never derived from the per-minute limit
    client.patch("/settings/plan", json={"monthly_api_request_limit": 1000}, headers=org["h"])
    data = client.get("/usage/limits", headers=org["h"]).json()
    assert data["remaining"]["api_requests"] == 1000 and data["limits"]["api_rate_limit"] == 100


def test_monthly_quota_returns_429_with_retry_after(client, org, session_factory):
    assert client.patch("/settings/plan", json={"monthly_api_request_limit": 2}, headers=org["h"]).status_code == 200
    live, test = api_key(client, org), api_key(client, org, env="test")
    assert client.get("/v1/tickets/TKT-NOPE", headers=K(live)).status_code == 404
    assert client.get("/v1/tickets/TKT-NOPE", headers=K(live)).status_code == 404
    r = client.get("/v1/tickets/TKT-NOPE", headers=K(live))
    assert r.status_code == 429 and code(r) == "monthly_quota_exceeded"
    retry = int(r.headers["Retry-After"])
    assert 0 < retry <= 31 * 86400 and r.json()["detail"]["limit"] == 2
    assert client.get("/v1/tickets/TKT-NOPE", headers=K(test)).status_code == 404  # test keys: no quota
    assert logs(session_factory, org["id"])[2] == (429, False, "production", "monthly_quota_exceeded")
    assert record(session_factory, org["id"]).api_requests == 2
    # Removing the quota (null) restores the plan default (unlimited).
    client.patch("/settings/plan", json={"monthly_api_request_limit": None}, headers=org["h"])
    assert client.get("/v1/tickets/TKT-NOPE", headers=K(live)).status_code == 404


# ── Reconciliation and closed periods ────────────────────────────────────────

def reconcile(session_factory, org_id, period=None):
    async def _go():
        async with session_factory() as db:
            return await usage_service.reconcile_usage(db, org_id, period or up.current_period(), reason="test")
    return run(_go())


def test_reconciliation_detects_missing_and_duplicate_counts(client, org, session_factory):
    live = api_key(client, org)
    for _ in range(3):
        portal_ticket(client, org["h"])
    client.get("/v1/tickets/TKT-NOPE", headers=K(live))
    assert reconcile(session_factory, org["id"])["differences"] == {}
    # Simulate a duplicate count and a lost one.
    sql(session_factory, "UPDATE usage_records SET tickets_created = tickets_created + 2, "
        "api_requests = api_requests - 1 WHERE organization_id = :o", o=org["id"])
    out = reconcile(session_factory, org["id"])
    assert out["differences"] == {"tickets_created": -2, "api_requests": 1}
    rec = record(session_factory, org["id"])
    assert rec.tickets_created == 3 and rec.api_requests == 1
    ev = UsageEventORM
    assert count(session_factory, ev, ev.event_type == "adjustment", ev.id == out["adjustment_id"]) == 1

    async def _adj():
        async with session_factory() as db:
            return (await db.get(UsageEventORM, out["adjustment_id"])).metadata_json
    meta = run(_adj())
    assert meta["reason"] == "test" and meta["deltas"] == out["differences"]
    assert reconcile(session_factory, org["id"])["differences"] == {}


def test_reconciliation_prices_runs_once_a_price_exists(client, org, session_factory):
    ai(session_factory, org["id"], "AIR-NEW", model="gemini-9-ultra", p=1_000_000, c=0)
    assert record(session_factory, org["id"]).llm_cost_usd == Decimal("0")

    async def _price():
        async with session_factory() as db:
            await usage_service.add_price(db, model="gemini-9-ultra", input_per_1m="2.5", output_per_1m="5",
                                          effective_from=datetime(2026, 1, 1), source="test", created_by="t")
            await db.commit()
    run(_price())
    out = reconcile(session_factory, org["id"])
    assert out["priced_events"] == 1 and out["differences"] == {"llm_cost_usd": "2.500000"}
    assert record(session_factory, org["id"]).llm_cost_usd == Decimal("2.5")
    assert client.get("/usage/summary", headers=org["h"]).json()["unpriced_runs"] == 0


def test_closed_period_changes_only_through_adjustments(session_factory, org):
    past = up.shift_period(up.current_period(), -2)

    async def _direct():
        async with session_factory() as db:
            with pytest.raises(ValueError, match="closed"):
                await usage_service._bump(db, org["id"], past, tickets_created=1)
    run(_direct())
    # A ledger row of that period (e.g. found late) is applied by reconciliation, as an adjustment.
    sql(session_factory, "INSERT INTO usage_events (id, organization_id, event_type, resource_id, environment, "
        "billable, period, idempotency_key, created_at) VALUES ('UGE-LATE', :o, 'ticket_created', 'TKT-OLD', "
        "'production', 1, :p, 'ticket_created:TKT-OLD', :t)", o=org["id"], p=past, t=up.period_bounds(past)[0])
    out = reconcile(session_factory, org["id"], past)
    assert out["differences"] == {"tickets_created": 1} and out["adjustment_id"]
    assert record(session_factory, org["id"], past).tickets_created == 1


# ── Permissions ──────────────────────────────────────────────────────────────

def test_costs_visible_to_admin_only(client, org, session_factory):
    seed_prices(session_factory)
    ai(session_factory, org["id"], "AIR-C")
    admin = client.get("/usage/summary", headers=org["h"]).json()
    assert admin["llm_cost_usd"] == pytest.approx(0.000225) and admin["costs_visible"] is True
    assert client.get("/usage/history?months=1", headers=org["h"]).json()[-1]["llm_cost_usd"] is not None
    for h in (org["dev_h"], org["viewer_h"]):
        s = client.get("/usage/summary", headers=h).json()
        assert s["llm_cost_usd"] is None and s["costs_visible"] is False
        assert s["ai_runs_executed"] == 1 and s["llm_prompt_tokens"] == 1000  # counts stay visible
        assert client.get("/usage/history?months=1", headers=h).json()[-1]["llm_cost_usd"] is None
        assert client.get("/dashboard/summary", headers=h).json()["usage"]["llm_cost_usd"] is None
        for path in ("/usage/ai-costs", "/usage/requests", "/usage/requests/summary"):
            assert client.get(path, headers=h).status_code == 403, path
    for path in ("/usage/ai-costs", "/usage/requests", "/usage/requests/summary"):
        assert client.get(path, headers=org["h"]).status_code == 200, path


# ── Derived metrics ──────────────────────────────────────────────────────────

def test_knowledge_chunks_count_only_live_indexes(client, org, session_factory):
    o = org["id"]
    sql(session_factory, "INSERT INTO knowledge_documents (id, organization_id, source_id, title, content_type, "
        "storage_provider, status, environment, cleanup_attempts, active_version_id, created_at, updated_at) VALUES "
        "('D1', :o, 'S', 'live', 'text/plain', 'local', 'ingested', 'production', 0, 'V1', :t, :t), "
        "('D2', :o, 'S', 'failed', 'text/plain', 'local', 'failed', 'production', 0, 'V2', :t, :t)",
        o=o, t=datetime(2026, 1, 1))
    sql(session_factory, "INSERT INTO knowledge_document_versions (id, organization_id, document_id, version_number, "
        "status, content_type, storage_provider, indexed_job_id, created_at, updated_at) VALUES "
        "('V0', :o, 'D1', 1, 'superseded', 'text/plain', 'local', NULL, :t, :t), "
        "('V1', :o, 'D1', 2, 'ingested', 'text/plain', 'local', 'J1', :t, :t), "
        "('V2', :o, 'D2', 1, 'failed', 'text/plain', 'local', 'J2', :t, :t)", o=o, t=datetime(2026, 1, 1))
    rows = [("C1", "D1", "V1", "J1"), ("C2", "D1", "V1", "J1"), ("C3", "D1", "V1", "J-OLD"),
            ("C4", "D1", "V0", "J0"), ("C5", "D2", "V2", "J2")]
    for cid, doc, ver, idx in rows:
        sql(session_factory, "INSERT INTO knowledge_chunks (id, organization_id, document_id, version_id, index_id, "
            "chunk_index, content, content_hash, created_at) VALUES (:i, :o, :d, :v, :x, :i, 'c', 'h', '2026')",
            i=cid, o=o, d=doc, v=ver, x=idx)
    assert client.get("/usage/summary", headers=org["h"]).json()["knowledge_chunks"] == 2


def test_active_users_exclude_deactivated_and_removed(client, org, session_factory):
    assert client.get("/usage/summary", headers=org["h"]).json()["active_users"] == 3
    sql(session_factory, "UPDATE users SET is_active = 0 WHERE email = 'dev@acme.example.com'")
    sql(session_factory, "UPDATE users SET removed_at = :t WHERE email = 'viewer@acme.example.com'",
        t=datetime(2026, 12, 1))
    assert client.get("/usage/summary", headers=org["h"]).json()["active_users"] == 1


# ── Retention ────────────────────────────────────────────────────────────────

def test_archive_task_deletes_nothing(session_factory, org, monkeypatch):
    from app.background import tasks

    sql(session_factory, "INSERT INTO usage_records (id, organization_id, period, tickets_created, ai_runs_executed, "
        "llm_prompt_tokens, llm_completion_tokens, llm_cost_usd, api_requests, created_at, updated_at) "
        "VALUES ('USG-OLD', :o, '2020-01', 4, 0, 0, 0, 0, 0, :t, :t)", o=org["id"], t=datetime(2020, 1, 1))
    sql(session_factory, "INSERT INTO usage_events (id, organization_id, event_type, environment, billable, period, "
        "idempotency_key, created_at) VALUES ('UGE-OLD', :o, 'ticket_created', 'production', 1, '2020-01', "
        "'ticket_created:T-OLD', :t)", o=org["id"], t=datetime(2020, 1, 1))
    monkeypatch.setattr(tasks, "SessionLocal", session_factory)
    out = tasks.archive_old_usage_records()
    assert out["archived_records"] == 0 and out["deleted"] == 0
    assert out["records_older"] == 1 and out["events_older"] == 1
    assert count(session_factory, UsageRecordORM) == 1 and count(session_factory, UsageEventORM) == 1


# ── Isolation ────────────────────────────────────────────────────────────────

def test_usage_endpoints_only_show_own_organization(client, org, other, session_factory):
    seed_prices(session_factory)
    ai(session_factory, other["id"], "AIR-OTHER")
    for _ in range(2):
        portal_ticket(client, other["h"])
    rival_key = api_key(client, other)
    client.get("/v1/tickets/TKT-NOPE", headers=K(rival_key))

    s = client.get("/usage/summary", headers=org["h"]).json()
    assert (s["tickets_created"], s["ai_runs_executed"], s["api_requests"]) == (0, 0, 0)
    assert client.get("/usage/ai-costs", headers=org["h"]).json() == []
    assert client.get("/usage/requests", headers=org["h"]).json()["total"] == 0
    assert client.get("/usage/requests/summary", headers=org["h"]).json()["total_requests"] == 0
    assert all(h["tickets_created"] == 0 for h in client.get("/usage/history", headers=org["h"]).json())
    assert client.get("/usage/limits", headers=org["h"]).json()["usage"]["tickets_created"] == 0
    assert client.get("/usage/summary", headers=other["h"]).json()["tickets_created"] == 2


# ── Platform admin: prices and reconciliation ────────────────────────────────



def test_platform_admin_prices_and_reconcile(client, org, session_factory):
    pa = platform_headers(client)
    body = {"model": "gemini-3.0-flash", "input_per_1m": "0.2", "output_per_1m": "0.8",
            "effective_from": "2026-12-01T00:00:00", "source": "https://example.com/pricing",
            "reason": "provider price list update"}
    r = client.post("/platform-admin/api/model-prices", json=body, headers=pa)
    assert r.status_code == 201 and r.json()["input_per_1m"] == "0.200000"
    r = client.post("/platform-admin/api/model-prices", json=body, headers=pa)
    assert r.status_code == 409 and code(r) == "price_exists"
    for bad in ("-1", "0.0000001", "abc"):
        r = client.post("/platform-admin/api/model-prices", json={**body, "input_per_1m": bad,
                                                                   "effective_from": "2026-12-02T00:00:00"}, headers=pa)
        assert r.status_code == 422 and code(r) == "invalid_price", bad
    newer = {**body, "input_per_1m": "0.3", "effective_from": "2026-12-10T00:00:00"}
    assert client.post("/platform-admin/api/model-prices", json=newer, headers=pa).status_code == 201
    items = client.get("/platform-admin/api/model-prices?model=gemini-3.0-flash", headers=pa).json()["items"]
    assert [i["input_per_1m"] for i in items] == ["0.200000", "0.300000"]  # the old row is not edited
    # Company users cannot manage prices.
    assert client.get("/platform-admin/api/model-prices", headers=org["h"]).status_code in (401, 403)
    assert client.post("/platform-admin/api/model-prices", json=body, headers=org["h"]).status_code in (401, 403)

    portal_ticket(client, org["h"])
    sql(session_factory, "UPDATE usage_records SET tickets_created = 9 WHERE organization_id = :o", o=org["id"])
    why = {"reason": "counter drift reported"}
    assert client.post(f"/platform-admin/api/companies/{org['id']}/usage/reconcile", headers=pa).status_code == 422
    r = client.post(f"/platform-admin/api/companies/{org['id']}/usage/reconcile", json=why, headers=pa)
    assert r.status_code == 200 and r.json()["differences"] == {"tickets_created": -8}
    assert client.post(f"/platform-admin/api/companies/{org['id']}/usage/reconcile?period=2099-01",
                       json=why, headers=pa).status_code == 422
    assert client.post("/platform-admin/api/companies/ORG-NOPE/usage/reconcile", json=why,
                       headers=pa).status_code == 404
    assert client.post(f"/platform-admin/api/companies/{org['id']}/usage/reconcile", json=why,
                       headers=org["h"]).status_code in (401, 403)
