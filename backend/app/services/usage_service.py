"""Usage accounting (doc 16): ledger writes, exact aggregates, pricing, reads, reconciliation.

Sources of truth
- ``usage_events``: tickets (``ticket_created:<ticket_id>``), AI runs (``ai_run:<ai_run_id>``),
  failed AI runs (non-billable) and reconciliation adjustments (``adjustment:<uuid>``).
- ``api_request_logs``: API requests (one row per request, ``billable``).
- ``usage_records``: production totals per period, changed in the same transaction as the ledger
  row, only when that row was actually inserted (a retry never counts twice).

Writers never commit; the caller's transaction (ticket, request log, AI run) decides.
Readers never write.
"""

from __future__ import annotations

import logging
import uuid
from collections import defaultdict
from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import usage_policy as up
from app.models.api_request_log import ApiRequestLogORM
from app.models.usage import ModelPriceORM, UsageEventORM, UsageRecordORM

logger = logging.getLogger(__name__)

# ── Seed price list (USD per 1M tokens) ──────────────────────────────────────
# Seeded into ``model_prices`` by migration f4a5b6c7d8e9 with effective_from 2026-06-01.
# Costs are computed from ``model_prices`` only; this dict is the seed and a reference.
PRICING_SOURCE_URL = "https://cloud.google.com/vertex-ai/generative-ai/pricing"
PRICES_EFFECTIVE_FROM = datetime(2026, 6, 1)

MODEL_PRICING: dict[str, dict[str, str]] = {
    "gemini-1.5-flash": {"input_per_1m": "0.075", "output_per_1m": "0.300"},
    "gemini-1.5-pro": {"input_per_1m": "1.25", "output_per_1m": "5.00"},
    "gemini-2.0-flash": {"input_per_1m": "0.10", "output_per_1m": "0.40"},
    "gemini-2.0-pro": {"input_per_1m": "2.00", "output_per_1m": "8.00"},
    "text-embedding-004": {"input_per_1m": "0.00", "output_per_1m": "0.00"},
}

UNKNOWN_MODEL = "unknown"
_MICRO = Decimal("0.000001")
_ZERO = Decimal("0")
# A write that started just before midnight UTC on the 1st may commit a moment after it.
_PERIOD_GRACE = timedelta(minutes=5)
_unpriced_warned: set[tuple[str, str]] = set()


def get_current_period() -> str:
    """Current billing period (UTC calendar month) as YYYY-MM."""
    return up.current_period()


def normalize_model(model: str | None) -> str:
    name = (model or "").strip()
    if name.startswith("models/"):
        name = name[len("models/"):]
    return name or UNKNOWN_MODEL


def to_money(value) -> Decimal:
    return Decimal(str(value or 0)).quantize(_MICRO, rounding=ROUND_HALF_UP)


def money_out(value) -> float:
    """Response representation (unchanged JSON number), rounded to micro-dollars."""
    return float(to_money(value))


def compute_cost(prompt_tokens: int, completion_tokens: int, input_per_1m, output_per_1m) -> Decimal:
    up.check_count(prompt_tokens, "prompt_tokens")
    up.check_count(completion_tokens, "completion_tokens")
    raw = (Decimal(prompt_tokens) * Decimal(str(input_per_1m))
           + Decimal(completion_tokens) * Decimal(str(output_per_1m))) / Decimal(1_000_000)
    return raw.quantize(_MICRO, rounding=ROUND_HALF_UP)


def estimate_cost(prompt_tokens: int, completion_tokens: int, model: str) -> Decimal | None:
    """Cost from the seed price list; ``None`` for an unknown model (no default price)."""
    pricing = MODEL_PRICING.get(normalize_model(model))
    if pricing is None:
        return None
    return compute_cost(prompt_tokens, completion_tokens, pricing["input_per_1m"], pricing["output_per_1m"])


async def price_for(db: AsyncSession, model: str | None, at: datetime) -> ModelPriceORM | None:
    """The price whose effective window contains ``at`` (latest effective_from wins)."""
    name = normalize_model(model)
    if name == UNKNOWN_MODEL:
        return None
    result = await db.execute(
        select(ModelPriceORM)
        .where(
            ModelPriceORM.model == name,
            ModelPriceORM.effective_from <= at,
            or_(ModelPriceORM.effective_to.is_(None), ModelPriceORM.effective_to > at),
        )
        .order_by(ModelPriceORM.effective_from.desc())
        .limit(1)
    )
    return result.scalar_one_or_none()


# ── Aggregate rows ───────────────────────────────────────────────────────────


def _dialect_insert(db: AsyncSession):
    dialect = db.bind.dialect.name if db.bind is not None else "sqlite"
    if dialect == "postgresql":
        from sqlalchemy.dialects.postgresql import insert
    else:
        from sqlalchemy.dialects.sqlite import insert
    return insert


async def _insert_record_if_missing(db: AsyncSession, organization_id: str, period: str) -> None:
    insert = _dialect_insert(db)
    await db.execute(
        insert(UsageRecordORM)
        .values(organization_id=organization_id, period=period)
        .on_conflict_do_nothing(index_elements=["organization_id", "period"])
    )


async def read_record(db: AsyncSession, organization_id: str, period: str) -> UsageRecordORM | None:
    """Read-only: the period's aggregate, or None (no row is created)."""
    result = await db.execute(
        select(UsageRecordORM)
        .where(UsageRecordORM.organization_id == organization_id, UsageRecordORM.period == period)
        .execution_options(populate_existing=True)
    )
    return result.scalar_one_or_none()


async def get_or_create_record(db: AsyncSession, organization_id: str, period: str | None = None) -> UsageRecordORM:
    """Writer helper: the period's aggregate, created race-free if missing (never used by reads)."""
    period = period or get_current_period()
    record = await read_record(db, organization_id, period)
    if record:
        return record
    await _insert_record_if_missing(db, organization_id, period)
    return await read_record(db, organization_id, period)


async def lock_record(db: AsyncSession, organization_id: str, period: str | None = None) -> UsageRecordORM:
    """Create the row if missing (race-free) and lock it (``SELECT … FOR UPDATE``) for this transaction."""
    period = period or get_current_period()
    await _insert_record_if_missing(db, organization_id, period)
    result = await db.execute(
        select(UsageRecordORM)
        .where(UsageRecordORM.organization_id == organization_id, UsageRecordORM.period == period)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return result.scalar_one()


def _check_open(period: str, now: datetime | None = None) -> None:
    """Closed periods change only through reconciliation adjustments."""
    now = now or up.utc_now()
    if up.is_closed(period, now - _PERIOD_GRACE):
        raise ValueError(f"usage period {period} is closed; use reconciliation adjustments")


async def _bump(db: AsyncSession, organization_id: str, period: str, *, cost: Decimal | None = None,
                **counts: int) -> None:
    """One atomic ``UPDATE … SET x = x + :n`` (no Python read-modify-write)."""
    values: dict = {}
    for name, n in counts.items():
        if name not in up.COUNTERS:
            raise ValueError(f"unknown usage counter {name!r}")
        up.check_count(n, name)
        if n:
            values[name] = getattr(UsageRecordORM, name) + n
    if cost is not None:
        if not isinstance(cost, Decimal) or cost < 0:
            raise ValueError(f"cost must be a Decimal >= 0, got {cost!r}")
        if cost:
            values["llm_cost_usd"] = UsageRecordORM.llm_cost_usd + to_money(cost)
    if not values:
        return
    _check_open(period)
    await _insert_record_if_missing(db, organization_id, period)
    values["updated_at"] = up.utc_now()
    await db.execute(
        update(UsageRecordORM)
        .where(UsageRecordORM.organization_id == organization_id, UsageRecordORM.period == period)
        .values(**values)
        .execution_options(synchronize_session=False)
    )


async def add_tickets_created(db: AsyncSession, organization_id: str, period: str | None = None) -> None:
    """Atomic ``tickets_created + 1`` without a ledger row (prefer ``record_ticket_created``)."""
    await _bump(db, organization_id, period or get_current_period(), tickets_created=1)


# ── Ledger writes ────────────────────────────────────────────────────────────


async def _insert_event(db: AsyncSession, **values) -> str | None:
    """INSERT … ON CONFLICT DO NOTHING; the new id, or None when the key was already recorded."""
    insert = _dialect_insert(db)
    event_id = values.pop("id", None) or f"UGE-{uuid.uuid4().hex[:12].upper()}"
    values.setdefault("created_at", up.utc_now())
    if "metadata_json" in values:
        values["metadata"] = values.pop("metadata_json")
    result = await db.execute(
        insert(UsageEventORM.__table__)
        .values(id=event_id, **values)
        .on_conflict_do_nothing(index_elements=["organization_id", "event_type", "idempotency_key"])
        .returning(UsageEventORM.__table__.c.id)
    )
    return result.scalar_one_or_none()


async def record_ticket_created(
    db: AsyncSession, organization_id: str, ticket_id: str, environment: str, *, period: str | None = None,
) -> bool:
    """Ledger row ``ticket_created:<id>`` and, for production, ``tickets_created + 1``.

    Call in the ticket's transaction (after its insert). Returns True when counted toward the plan.
    """
    environment = environment if environment in up.ENVIRONMENTS else up.PRODUCTION
    period = period or get_current_period()
    billable = environment == up.PRODUCTION
    inserted = await _insert_event(
        db,
        organization_id=organization_id,
        event_type=up.EV_TICKET_CREATED,
        resource_id=ticket_id,
        environment=environment,
        billable=billable,
        period=period,
        idempotency_key=f"ticket_created:{ticket_id}",
    )
    if inserted and billable:
        await _bump(db, organization_id, period, tickets_created=1)
    return bool(inserted and billable)


async def record_ai_run(
    db: AsyncSession,
    *,
    organization_id: str,
    ai_run_id: str,
    model: str | None,
    prompt_tokens: int = 0,
    completion_tokens: int = 0,
    environment: str = up.PRODUCTION,
    succeeded: bool = True,
    attempt: str | None = None,
    quota_reserved: bool = False,
) -> dict:
    """Ledger row for an AI run, priced from ``model_prices`` at the event time.

    Successful production runs are billable (``ai_run:<id>``, counted once). Failed runs record
    their tokens as non-billable ``ai_run_failed`` (one row per attempt). Unknown model → tokens
    kept, ``cost_usd`` NULL, ``cost_status`` unpriced; no default price is ever applied.

    ``quota_reserved`` (doc 19): the run already took its ``ai_runs_executed`` unit at start
    (``reserve_ai_run``), so a successful run adds only tokens and cost here. Releasing the
    reservation of a failed run is the caller's job (``release_ai_run``).
    """
    up.check_count(prompt_tokens, "prompt_tokens")
    up.check_count(completion_tokens, "completion_tokens")
    now = up.utc_now()
    period = up.period_of(now)
    environment = environment if environment in up.ENVIRONMENTS else up.PRODUCTION
    name = normalize_model(model)
    price = await price_for(db, name, now)
    if price is not None:
        cost: Decimal | None = compute_cost(prompt_tokens, completion_tokens, price.input_per_1m, price.output_per_1m)
        cost_status = up.COST_PRICED
    else:
        cost, cost_status = None, up.COST_UNPRICED
        if (name, period) not in _unpriced_warned:
            _unpriced_warned.add((name, period))
            logger.warning("usage: no price for model %r in %s; AI run tokens recorded unpriced", name, period)
    billable = succeeded and environment == up.PRODUCTION
    if succeeded:
        event_type, key = up.EV_AI_RUN, f"ai_run:{ai_run_id}"
    else:
        event_type, key = up.EV_AI_RUN_FAILED, f"ai_run_failed:{ai_run_id}:{attempt or uuid.uuid4().hex[:8]}"
    inserted = await _insert_event(
        db,
        organization_id=organization_id,
        event_type=event_type,
        resource_id=ai_run_id,
        environment=environment,
        billable=billable,
        period=period,
        idempotency_key=key,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        cost_usd=cost,
        cost_status=cost_status,
        metadata_json={"model": name, "price_id": price.id if price else None},
        created_at=now,
    )
    if inserted and billable:
        await _bump(
            db, organization_id, period, cost=cost,
            ai_runs_executed=0 if quota_reserved else 1,
            llm_prompt_tokens=prompt_tokens, llm_completion_tokens=completion_tokens,
        )
        if cost:
            # Doc 19: platform-only alert when the month's AI cost passes AI_COST_ALERT_USD.
            from app.services.billing_service import record_ai_cost_alert

            record = await read_record(db, organization_id, period)
            if record is not None:
                await record_ai_cost_alert(db, organization_id, period, float(record.llm_cost_usd or 0))
    return {"counted": bool(inserted and billable), "duplicate": inserted is None, "cost_usd": cost,
            "cost_status": cost_status, "period": period}


async def record_api_request_usage(db: AsyncSession, entry: ApiRequestLogORM,
                                   quota_period: str | None = None) -> None:
    """Called with a new request-log row (same transaction): mark billable and count it.

    ``quota_period`` (doc 19): the request reserved one unit of the monthly quota at admission.
    Billable → already counted (no second bump). Not billable (5xx, 429) → release it once.
    """
    entry.billable = up.is_billable_request(entry.environment, entry.status_code)
    if quota_period:
        if not entry.billable:
            await release_api_request(db, entry.organization_id, quota_period)
        return
    if entry.billable:
        await _bump(db, entry.organization_id, up.period_of(entry.created_at), api_requests=1)


# ── Monthly API quota (doc 19: strict, reserved at admission) ─────────────────


async def reserve_api_request(db: AsyncSession, organization_id: str, environment: str | None, *,
                              now: datetime | None = None) -> str | None:
    """Reserve one request of ``monthly_api_request_limit`` before the request runs. COMMITS.

    One conditional ``UPDATE … SET api_requests = api_requests + 1 WHERE api_requests < limit``
    (after the insert-if-missing), so concurrent requests can never be counted past the limit.
    0 rows → 429 ``monthly_quota_exceeded`` with Retry-After. Returns the reserved period, or
    None when nothing was reserved (test key, unlimited organization: counted at log time).
    """
    if (environment or up.PRODUCTION) != up.PRODUCTION:
        return None
    from app.services.billing_service import get_org_limits, record_usage_alerts

    limit = (await get_org_limits(db, organization_id)).get("monthly_api_request_limit")
    if limit is None:
        return None
    period = up.period_of(now) if now else get_current_period()
    await _insert_record_if_missing(db, organization_id, period)
    result = await db.execute(
        update(UsageRecordORM)
        .where(UsageRecordORM.organization_id == organization_id, UsageRecordORM.period == period,
               UsageRecordORM.api_requests < limit)
        .values(api_requests=UsageRecordORM.api_requests + 1, updated_at=up.utc_now())
        .returning(UsageRecordORM.api_requests)
        .execution_options(synchronize_session=False)
    )
    used = result.scalar_one_or_none()
    if used is None:
        await db.commit()
        record = await read_record(db, organization_id, period)
        current = record.api_requests if record else limit
        retry = up.seconds_until_next_period()
        raise up.UsageRuleError(
            "monthly_quota_exceeded", 429, current=current, limit=limit, period=period,
            retry_after=retry, headers={"Retry-After": str(retry)},
        )
    await record_usage_alerts(db, organization_id, "api_requests", used, limit, period=period, previous=used - 1)
    await db.commit()
    return period


async def release_api_request(db: AsyncSession, organization_id: str, period: str) -> None:
    """Give back one reserved request (it ended non-billable). Never below 0. Caller commits."""
    await db.execute(
        update(UsageRecordORM)
        .where(UsageRecordORM.organization_id == organization_id, UsageRecordORM.period == period,
               UsageRecordORM.api_requests > 0)
        .values(api_requests=UsageRecordORM.api_requests - 1, updated_at=up.utc_now())
        .execution_options(synchronize_session=False)
    )


# ── Monthly AI-run limit (doc 19: reserved before a run starts) ───────────────


async def reserve_ai_run(db: AsyncSession, organization_id: str, environment: str | None) -> str | None:
    """Reserve one AI run of ``monthly_ai_run_limit`` (conditional increment of
    ``ai_runs_executed``). Production only; unlimited → None (counted on success as before).
    Over the limit → 402 ``ai_run_limit_exceeded``. Does NOT commit (the caller stores the
    reserved period on the run in the same transaction)."""
    if (environment or up.PRODUCTION) != up.PRODUCTION:
        return None
    from app.core.billing_policy import BillingRuleError
    from app.services.billing_service import get_org_limits, record_usage_alerts

    limit = (await get_org_limits(db, organization_id)).get("monthly_ai_run_limit")
    if limit is None:
        return None
    period = get_current_period()
    await _insert_record_if_missing(db, organization_id, period)
    result = await db.execute(
        update(UsageRecordORM)
        .where(UsageRecordORM.organization_id == organization_id, UsageRecordORM.period == period,
               UsageRecordORM.ai_runs_executed < limit)
        .values(ai_runs_executed=UsageRecordORM.ai_runs_executed + 1, updated_at=up.utc_now())
        .returning(UsageRecordORM.ai_runs_executed)
        .execution_options(synchronize_session=False)
    )
    used = result.scalar_one_or_none()
    if used is None:
        await db.rollback()
        raise BillingRuleError("ai_run_limit_exceeded", 402, limit=limit, period=period)
    await record_usage_alerts(db, organization_id, "ai_runs", used, limit, period=period, previous=used - 1)
    return period


async def release_ai_run(db: AsyncSession, ai_run_id: str) -> bool:
    """Release a failed run's reservation exactly once: clear ``ai_runs.quota_period`` with a
    conditional UPDATE, and only the caller that cleared it decrements. Caller commits."""
    from app.models.ai import AIRunORM

    row = (await db.execute(
        select(AIRunORM.organization_id, AIRunORM.quota_period).where(AIRunORM.id == ai_run_id)
    )).first()
    if row is None or row.quota_period is None:
        return False
    cleared = await db.execute(
        update(AIRunORM).where(AIRunORM.id == ai_run_id, AIRunORM.quota_period == row.quota_period)
        .values(quota_period=None)
        .execution_options(synchronize_session=False)
    )
    if not cleared.rowcount:
        return False
    await db.execute(
        update(UsageRecordORM)
        .where(UsageRecordORM.organization_id == row.organization_id, UsageRecordORM.period == row.quota_period,
               UsageRecordORM.ai_runs_executed > 0)
        .values(ai_runs_executed=UsageRecordORM.ai_runs_executed - 1, updated_at=up.utc_now())
        .execution_options(synchronize_session=False)
    )
    return True


# ── Monthly API quota (read-only check) ───────────────────────────────────────


async def check_monthly_api_quota(db: AsyncSession, organization_id: str, environment: str | None) -> None:
    """429 monthly_quota_exceeded when a production key's org used its monthly request quota."""
    if (environment or up.PRODUCTION) != up.PRODUCTION:
        return
    from app.services.billing_service import get_org_limits

    limit = (await get_org_limits(db, organization_id)).get("monthly_api_request_limit")
    if limit is None:
        return
    period = get_current_period()
    record = await read_record(db, organization_id, period)
    used = record.api_requests if record else 0
    if used >= limit:
        retry = up.seconds_until_next_period()
        raise up.UsageRuleError(
            "monthly_quota_exceeded", 429, current=used, limit=limit, period=period,
            retry_after=retry, headers={"Retry-After": str(retry)},
        )


# ── Reads (never write) ──────────────────────────────────────────────────────


async def _live_chunk_count(db: AsyncSession, organization_id: str) -> int:
    """Chunks of live indexes only: the active version's indexed build of an ingested document."""
    from app.models.knowledge import KnowledgeChunkORM, KnowledgeDocumentORM, KnowledgeDocumentVersionORM

    result = await db.execute(
        select(func.count())
        .select_from(KnowledgeChunkORM)
        .join(KnowledgeDocumentVersionORM, KnowledgeDocumentVersionORM.id == KnowledgeChunkORM.version_id)
        .join(KnowledgeDocumentORM, KnowledgeDocumentORM.id == KnowledgeChunkORM.document_id)
        .where(
            KnowledgeChunkORM.organization_id == organization_id,
            KnowledgeDocumentORM.active_version_id == KnowledgeDocumentVersionORM.id,
            KnowledgeDocumentVersionORM.indexed_job_id == KnowledgeChunkORM.index_id,
            KnowledgeDocumentORM.status == "ingested",
        )
    )
    return int(result.scalar_one() or 0)


async def _active_user_count(db: AsyncSession, organization_id: str) -> int:
    from app.models.org import UserORM

    result = await db.execute(
        select(func.count()).select_from(UserORM).where(
            UserORM.organization_id == organization_id,
            UserORM.is_active.is_(True),
            UserORM.removed_at.is_(None),
        )
    )
    return int(result.scalar_one() or 0)


async def _unpriced_runs(db: AsyncSession, organization_id: str, period: str) -> int:
    result = await db.execute(
        select(func.count()).select_from(UsageEventORM).where(
            UsageEventORM.organization_id == organization_id,
            UsageEventORM.period == period,
            UsageEventORM.event_type == up.EV_AI_RUN,
            UsageEventORM.billable.is_(True),
            UsageEventORM.cost_status == up.COST_UNPRICED,
        )
    )
    return int(result.scalar_one() or 0)


async def environment_totals(db: AsyncSession, organization_id: str, period: str, environment: str) -> dict:
    """Totals of one environment computed from the ledgers (test usage is never in usage_records)."""
    ev = await db.execute(
        select(
            UsageEventORM.event_type,
            func.count(),
            func.coalesce(func.sum(UsageEventORM.prompt_tokens), 0),
            func.coalesce(func.sum(UsageEventORM.completion_tokens), 0),
        )
        .where(
            UsageEventORM.organization_id == organization_id,
            UsageEventORM.period == period,
            UsageEventORM.environment == environment,
            UsageEventORM.event_type.in_((up.EV_TICKET_CREATED, up.EV_AI_RUN)),
        )
        .group_by(UsageEventORM.event_type)
    )
    rows = {r[0]: r for r in ev.all()}
    start, end = up.period_bounds(period)
    env_filter = (
        ApiRequestLogORM.environment == environment
        if environment == up.TEST
        else or_(ApiRequestLogORM.environment == environment, ApiRequestLogORM.environment.is_(None))
    )
    api = await db.execute(
        select(func.count()).select_from(ApiRequestLogORM).where(
            ApiRequestLogORM.organization_id == organization_id,
            ApiRequestLogORM.created_at >= start,
            ApiRequestLogORM.created_at < end,
            env_filter,
        )
    )
    ai = rows.get(up.EV_AI_RUN)
    return {
        "tickets_created": int(rows[up.EV_TICKET_CREATED][1]) if up.EV_TICKET_CREATED in rows else 0,
        "ai_runs_executed": int(ai[1]) if ai else 0,
        "llm_prompt_tokens": int(ai[2]) if ai else 0,
        "llm_completion_tokens": int(ai[3]) if ai else 0,
        "api_requests": int(api.scalar_one() or 0),
    }


def _record_counts(record: UsageRecordORM | None) -> dict:
    if record is None:
        return {name: 0 for name in up.COUNTERS} | {"llm_cost_usd": _ZERO}
    return {name: int(getattr(record, name) or 0) for name in up.COUNTERS} | {
        "llm_cost_usd": to_money(record.llm_cost_usd)
    }


async def get_usage_summary(
    db: AsyncSession, organization_id: str, period: str | None = None, *, include_costs: bool = True,
) -> dict:
    """Period summary (production / billable totals) with derived metrics. Never writes."""
    period = up.validate_period(period)
    counts = _record_counts(await read_record(db, organization_id, period))
    test = await environment_totals(db, organization_id, period, up.TEST)
    return {
        "period": period,
        "tickets_created": counts["tickets_created"],
        "ai_runs_executed": counts["ai_runs_executed"],
        "llm_prompt_tokens": counts["llm_prompt_tokens"],
        "llm_completion_tokens": counts["llm_completion_tokens"],
        "llm_total_tokens": counts["llm_prompt_tokens"] + counts["llm_completion_tokens"],
        "llm_cost_usd": money_out(counts["llm_cost_usd"]) if include_costs else None,
        "api_requests": counts["api_requests"],
        "knowledge_chunks": await _live_chunk_count(db, organization_id),
        "active_users": await _active_user_count(db, organization_id),
        # Added in doc 16.
        "currency": "USD",
        "costs_visible": include_costs,
        "unpriced_runs": await _unpriced_runs(db, organization_id, period),
        "closed": up.is_closed(period),
        "test_environment": {**test, "billed": False},
    }


async def get_usage_history(
    db: AsyncSession, organization_id: str, months: int = 12, *, include_costs: bool = True,
) -> list[dict]:
    """One row per period for the last ``months`` months (oldest first), zeros where nothing was used."""
    months = up.validate_months(months)
    periods = up.periods_back(months)
    result = await db.execute(
        select(UsageRecordORM).where(
            UsageRecordORM.organization_id == organization_id,
            UsageRecordORM.period >= periods[0],
            UsageRecordORM.period <= periods[-1],
        )
    )
    by_period = {r.period: r for r in result.scalars().all()}
    rows = []
    for period in periods:
        c = _record_counts(by_period.get(period))
        rows.append({
            "period": period,
            "tickets_created": c["tickets_created"],
            "ai_runs_executed": c["ai_runs_executed"],
            "llm_prompt_tokens": c["llm_prompt_tokens"],
            "llm_completion_tokens": c["llm_completion_tokens"],
            "llm_total_tokens": c["llm_prompt_tokens"] + c["llm_completion_tokens"],
            "llm_cost_usd": money_out(c["llm_cost_usd"]) if include_costs else None,
            "api_requests": c["api_requests"],
            "closed": up.is_closed(period),
        })
    return rows


async def get_ai_costs_breakdown(db: AsyncSession, organization_id: str, months: int = 6) -> list[dict]:
    """Billable AI runs per period and model (from the ledger)."""
    months = up.validate_months(months)
    first = up.periods_back(months)[0]
    result = await db.execute(
        select(UsageEventORM).where(
            UsageEventORM.organization_id == organization_id,
            UsageEventORM.event_type == up.EV_AI_RUN,
            UsageEventORM.billable.is_(True),
            UsageEventORM.period >= first,
        )
    )
    buckets: dict[tuple[str, str], dict] = defaultdict(
        lambda: {"runs": 0, "prompt_tokens": 0, "completion_tokens": 0, "cost_usd": _ZERO, "unpriced_runs": 0}
    )
    for ev in result.scalars().all():
        model = normalize_model((ev.metadata_json or {}).get("model"))
        b = buckets[(ev.period, model)]
        b["runs"] += 1
        b["prompt_tokens"] += ev.prompt_tokens or 0
        b["completion_tokens"] += ev.completion_tokens or 0
        if ev.cost_status == up.COST_UNPRICED or ev.cost_usd is None:
            b["unpriced_runs"] += 1
        else:
            b["cost_usd"] += to_money(ev.cost_usd)
    return [
        {"period": period, "model": model, "runs": d["runs"], "prompt_tokens": d["prompt_tokens"],
         "completion_tokens": d["completion_tokens"], "cost_usd": money_out(d["cost_usd"]),
         "unpriced_runs": d["unpriced_runs"], "currency": "USD"}
        for (period, model), d in sorted(buckets.items())
    ]


async def get_usage_limits(db: AsyncSession, organization_id: str, period: str | None = None) -> dict:
    from app.services.billing_service import get_usage_vs_limits

    return await get_usage_vs_limits(db, organization_id, period=period)


# ── Reconciliation ───────────────────────────────────────────────────────────


async def ledger_totals(db: AsyncSession, organization_id: str, period: str) -> dict:
    """Production totals recomputed from the ledgers."""
    tickets = await db.execute(
        select(func.count()).select_from(UsageEventORM).where(
            UsageEventORM.organization_id == organization_id, UsageEventORM.period == period,
            UsageEventORM.event_type == up.EV_TICKET_CREATED, UsageEventORM.billable.is_(True),
        )
    )
    ai = (await db.execute(
        select(
            func.count(),
            func.coalesce(func.sum(UsageEventORM.prompt_tokens), 0),
            func.coalesce(func.sum(UsageEventORM.completion_tokens), 0),
            func.coalesce(func.sum(UsageEventORM.cost_usd), 0),
        ).where(
            UsageEventORM.organization_id == organization_id, UsageEventORM.period == period,
            UsageEventORM.event_type == up.EV_AI_RUN, UsageEventORM.billable.is_(True),
        )
    )).one()
    start, end = up.period_bounds(period)
    api = await db.execute(
        select(func.count()).select_from(ApiRequestLogORM).where(
            ApiRequestLogORM.organization_id == organization_id, ApiRequestLogORM.billable.is_(True),
            ApiRequestLogORM.created_at >= start, ApiRequestLogORM.created_at < end,
        )
    )
    return {
        "tickets_created": int(tickets.scalar_one() or 0),
        "ai_runs_executed": int(ai[0] or 0),
        "llm_prompt_tokens": int(ai[1] or 0),
        "llm_completion_tokens": int(ai[2] or 0),
        "api_requests": int(api.scalar_one() or 0),
        "llm_cost_usd": to_money(ai[3]),
    }


async def _price_unpriced_events(db: AsyncSession, organization_id: str, period: str, adjustment_id: str) -> int:
    result = await db.execute(
        select(UsageEventORM).where(
            UsageEventORM.organization_id == organization_id, UsageEventORM.period == period,
            UsageEventORM.event_type.in_((up.EV_AI_RUN, up.EV_AI_RUN_FAILED)),
            UsageEventORM.cost_status == up.COST_UNPRICED,
        )
    )
    priced = 0
    for ev in result.scalars().all():
        price = await price_for(db, (ev.metadata_json or {}).get("model"), ev.created_at)
        if price is None:
            continue
        ev.cost_usd = compute_cost(ev.prompt_tokens or 0, ev.completion_tokens or 0,
                                   price.input_per_1m, price.output_per_1m)
        ev.cost_status = up.COST_PRICED
        ev.metadata_json = {**(ev.metadata_json or {}), "price_id": price.id, "priced_by": adjustment_id}
        priced += 1
    if priced:
        await db.flush()
    return priced


async def reconcile_usage(
    db: AsyncSession, organization_id: str, period: str, *, reason: str = "scheduled reconciliation",
    actor: str | None = None,
) -> dict:
    """Recompute the period's totals from the ledgers; correct the aggregate through an adjustment event.

    Prices previously unpriced AI runs when a price now covers them. Never edits silently: every
    change is one ``adjustment`` event (reason, before, after, deltas). Commits.
    """
    period = up.validate_period(period)
    adjustment_id = f"UGE-{uuid.uuid4().hex[:12].upper()}"
    priced = await _price_unpriced_events(db, organization_id, period, adjustment_id)
    truth = await ledger_totals(db, organization_id, period)
    existing = await read_record(db, organization_id, period)
    if existing is None and not any(truth.values()):
        await db.commit()
        return {"organization_id": organization_id, "period": period, "differences": {},
                "adjustment_id": None, "priced_events": priced, "ledger": _jsonable(truth)}
    record = await lock_record(db, organization_id, period)
    # Doc 19: AI runs that reserved a unit of this period and haven't finished yet are part of
    # the counter but not yet in the ledger.
    truth["ai_runs_executed"] += await _in_flight_ai_runs(db, organization_id, period)
    before = _record_counts(record)
    diffs = {}
    for name, value in truth.items():
        if before[name] != value:
            delta = value - before[name]
            diffs[name] = str(delta) if isinstance(delta, Decimal) else delta
    if diffs:
        await _insert_event(
            db,
            id=adjustment_id,
            organization_id=organization_id,
            event_type=up.EV_ADJUSTMENT,
            environment=up.PRODUCTION,
            billable=True,
            period=period,
            idempotency_key=f"adjustment:{adjustment_id}",
            metadata_json={"reason": reason, "actor": actor, "deltas": diffs,
                           "before": _jsonable(before), "after": _jsonable(truth), "priced_events": priced},
        )
        await db.execute(
            update(UsageRecordORM)
            .where(UsageRecordORM.id == record.id)
            .values(**truth, updated_at=up.utc_now())
            .execution_options(synchronize_session=False)
        )
        logger.warning("usage: reconciled org=%s period=%s differences=%s", organization_id, period, diffs)
    await db.commit()
    return {"organization_id": organization_id, "period": period, "differences": diffs,
            "adjustment_id": adjustment_id if diffs else None, "priced_events": priced,
            "ledger": _jsonable(truth)}


async def _in_flight_ai_runs(db: AsyncSession, organization_id: str, period: str) -> int:
    from app.models.ai import AIRunORM

    return int((await db.execute(
        select(func.count()).select_from(AIRunORM).where(
            AIRunORM.organization_id == organization_id, AIRunORM.quota_period == period,
            AIRunORM.status.in_(("queued", "running")),
        )
    )).scalar_one() or 0)


def _jsonable(values: dict) -> dict:
    return {k: (str(v) if isinstance(v, Decimal) else v) for k, v in values.items()}


async def organizations_with_usage(db: AsyncSession, periods: list[str]) -> list[str]:
    """Organizations with an aggregate or a ledger row in any of ``periods``."""
    ids: set[str] = set()
    for column, where in (
        (UsageRecordORM.organization_id, UsageRecordORM.period.in_(periods)),
        (UsageEventORM.organization_id, UsageEventORM.period.in_(periods)),
    ):
        ids.update((await db.execute(select(column).where(where).distinct())).scalars().all())
    bounds = [up.period_bounds(p) for p in periods]
    lo, hi = min(s for s, _ in bounds), max(e for _, e in bounds)
    ids.update((await db.execute(
        select(ApiRequestLogORM.organization_id)
        .where(and_(ApiRequestLogORM.created_at >= lo, ApiRequestLogORM.created_at < hi,
                    ApiRequestLogORM.billable.is_(True)))
        .distinct()
    )).scalars().all())
    return sorted(ids)


async def retention_report(db: AsyncSession, older_than_months: int = 24) -> dict:
    """Counts of usage history older than ``older_than_months`` (nothing is deleted)."""
    cutoff = up.shift_period(get_current_period(), -older_than_months)
    records = await db.execute(select(func.count()).select_from(UsageRecordORM).where(UsageRecordORM.period < cutoff))
    events = await db.execute(select(func.count()).select_from(UsageEventORM).where(UsageEventORM.period < cutoff))
    return {"cutoff_period": cutoff, "records_older": int(records.scalar_one() or 0),
            "events_older": int(events.scalar_one() or 0), "deleted": 0}


# ── Price list (platform admin) ──────────────────────────────────────────────


def price_dict(p: ModelPriceORM) -> dict:
    return {
        "id": p.id, "model": p.model, "input_per_1m": str(to_money(p.input_per_1m)),
        "output_per_1m": str(to_money(p.output_per_1m)), "currency": p.currency,
        "effective_from": p.effective_from.isoformat(),
        "effective_to": p.effective_to.isoformat() if p.effective_to else None,
        "source": p.source, "created_by": p.created_by, "created_at": p.created_at.isoformat(),
    }


async def list_prices(db: AsyncSession, model: str | None = None) -> list[ModelPriceORM]:
    query = select(ModelPriceORM).order_by(ModelPriceORM.model, ModelPriceORM.effective_from)
    if model:
        query = query.where(ModelPriceORM.model == normalize_model(model))
    return list((await db.execute(query)).scalars().all())


def _clean_price(value) -> Decimal:
    try:
        amount = Decimal(str(value))
    except Exception:
        raise up.UsageRuleError("invalid_price", 422)
    if not amount.is_finite() or amount < 0 or amount != amount.quantize(_MICRO) or amount >= Decimal("1000000"):
        raise up.UsageRuleError("invalid_price", 422)
    return amount


async def add_price(
    db: AsyncSession, *, model: str, input_per_1m, output_per_1m, effective_from: datetime | None,
    source: str | None, created_by: str | None,
) -> ModelPriceORM:
    """New effective row (never edits an existing one). The latest effective_from ≤ event time wins."""
    name = normalize_model(model)
    if name == UNKNOWN_MODEL:
        raise up.UsageRuleError("invalid_price", 422, message="model is required.")
    when = (effective_from.replace(tzinfo=None) if effective_from and effective_from.tzinfo else effective_from) \
        or up.utc_now()
    exists = await db.execute(
        select(ModelPriceORM.id).where(ModelPriceORM.model == name, ModelPriceORM.effective_from == when)
    )
    if exists.scalar_one_or_none():
        raise up.UsageRuleError("price_exists", 409)
    price = ModelPriceORM(
        model=name, input_per_1m=_clean_price(input_per_1m), output_per_1m=_clean_price(output_per_1m),
        currency="USD", effective_from=when, source=(source or "").strip()[:500] or None, created_by=created_by,
    )
    db.add(price)
    await db.flush()
    return price


async def ensure_seed_prices(db: AsyncSession) -> int:
    """Insert the seed price list (effective 2026-06-01) where missing; for databases built without
    migrations (tests, local SQLite). The migration seeds PostgreSQL itself. Flushes only."""
    added = 0
    for model, prices in MODEL_PRICING.items():
        exists = await db.execute(select(ModelPriceORM.id).where(
            ModelPriceORM.model == model, ModelPriceORM.effective_from == PRICES_EFFECTIVE_FROM))
        if exists.scalar_one_or_none():
            continue
        db.add(ModelPriceORM(model=model, input_per_1m=Decimal(prices["input_per_1m"]),
                             output_per_1m=Decimal(prices["output_per_1m"]), currency="USD",
                             effective_from=PRICES_EFFECTIVE_FROM, source=PRICING_SOURCE_URL))
        added += 1
    if added:
        await db.flush()
    return added
