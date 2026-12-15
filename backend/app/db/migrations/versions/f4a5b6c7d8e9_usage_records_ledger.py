"""Usage: ledger keys, billable flags, Numeric money, model prices, monthly API quota

Revision ID: f4a5b6c7d8e9
Revises: f3a4b5c6d7e8
Create Date: 2026-12-15 10:00:00.000000

Doc 16. No row is deleted and no usage_records total is changed (reconciliation reports
differences afterwards).

usage_events
  - environment (default production; AI-run events take their ticket's environment),
    billable (default true; false for test-environment events), period (from created_at),
    idempotency_key (ai_run:<resource_id>, else legacy:<id>), cost_status.
  - Duplicate ai_run events (same organization + resource_id): the oldest keeps the key; the
    others get idempotency_key duplicate:<id> and billable false. Count logged. (ticket_created
    rows left by an earlier upgrade/downgrade get ticket_created:<id> the same way, so a
    re-upgrade never backfills a ticket twice.)
  - cost_usd → Numeric(12,6). A negative legacy cost becomes NULL with cost_status unpriced
    (count logged); reconciliation can price it from model_prices.
  - Unique (organization_id, event_type, idempotency_key); CHECKs (environment, ≥ 0, cost_status).
  - ticket_created events backfilled for every existing ticket (production billable, test not).
usage_records
  - llm_cost_usd → Numeric(12,6); CHECK every counter ≥ 0. When legacy rows hold negative values
    the CHECK is added NOT VALID (new writes are checked, old rows kept as they are; count
    logged) — reconciliation corrects those totals with adjustment events.
api_request_logs
  - billable: true for production (or legacy NULL environment) requests with status < 500 and
    not 429; false otherwise. Index (organization_id, billable, created_at).
model_prices
  - new table, seeded from the previous hardcoded MODEL_PRICING (effective 2026-06-01).
organization_settings
  - monthly_api_request_limit (nullable; plans default to unlimited).

Downgrade drops what the upgrade added and converts the money columns back to float. Rows stay
(including backfilled ticket_created events, which the old schema can hold).
"""
import logging
from datetime import datetime

import sqlalchemy as sa
from alembic import op

revision = "f4a5b6c7d8e9"
down_revision = "f3a4b5c6d7e8"
branch_labels = None
depends_on = None

log = logging.getLogger("alembic.runtime.migration")

PRICING_SOURCE_URL = "https://cloud.google.com/vertex-ai/generative-ai/pricing"
SEED_PRICES = (
    ("gemini-1.5-flash", "0.075", "0.300"),
    ("gemini-1.5-pro", "1.25", "5.00"),
    ("gemini-2.0-flash", "0.10", "0.40"),
    ("gemini-2.0-pro", "2.00", "8.00"),
    ("text-embedding-004", "0.00", "0.00"),
)
RECORD_CHECK = (
    "tickets_created >= 0 AND ai_runs_executed >= 0 AND llm_prompt_tokens >= 0 "
    "AND llm_completion_tokens >= 0 AND llm_cost_usd >= 0 AND api_requests >= 0"
)
_NEW_ID = "'UGE-' || upper(substr(md5(random()::text || clock_timestamp()::text || {col}), 1, 12))"


def _scalar(sql: str, **params) -> int:
    return int(op.get_bind().execute(sa.text(sql), params).scalar() or 0)


def upgrade() -> None:
    bind = op.get_bind()

    # ── usage_events ─────────────────────────────────────────────────────────
    op.add_column("usage_events", sa.Column("environment", sa.String(16), nullable=False,
                                            server_default=sa.text("'production'")))
    op.add_column("usage_events", sa.Column("billable", sa.Boolean(), nullable=False,
                                            server_default=sa.text("true")))
    op.add_column("usage_events", sa.Column("period", sa.String(7), nullable=True))
    op.add_column("usage_events", sa.Column("idempotency_key", sa.String(200), nullable=True))
    op.add_column("usage_events", sa.Column("cost_status", sa.String(16), nullable=True))

    bind.execute(sa.text("UPDATE usage_events SET period = to_char(created_at, 'YYYY-MM')"))
    # AI-run and ticket events take their ticket's environment; test-environment events are not billable.
    bind.execute(sa.text(
        "UPDATE usage_events e SET environment = t.environment "
        "FROM ai_runs r JOIN tickets t ON t.id = r.ticket_id "
        "WHERE e.event_type IN ('ai_run', 'ai_run_failed') AND e.resource_id = r.id "
        "AND t.environment IN ('test', 'production')"
    ))
    bind.execute(sa.text(
        "UPDATE usage_events e SET environment = t.environment FROM tickets t "
        "WHERE e.event_type = 'ticket_created' AND e.resource_id = t.id AND t.environment IN ('test', 'production')"
    ))
    bind.execute(sa.text("UPDATE usage_events SET billable = false WHERE environment = 'test'"))

    duplicates = _scalar(
        "WITH ranked AS (SELECT id, row_number() OVER (PARTITION BY organization_id, event_type, resource_id "
        "ORDER BY created_at, id) AS rn FROM usage_events "
        "WHERE event_type IN ('ai_run', 'ticket_created') AND resource_id IS NOT NULL) "
        "SELECT count(*) FROM ranked WHERE rn > 1"
    )
    bind.execute(sa.text(
        "WITH ranked AS (SELECT id, row_number() OVER (PARTITION BY organization_id, event_type, resource_id "
        "ORDER BY created_at, id) AS rn FROM usage_events "
        "WHERE event_type IN ('ai_run', 'ticket_created') AND resource_id IS NOT NULL) "
        "UPDATE usage_events e SET idempotency_key = 'duplicate:' || e.id, billable = false "
        "FROM ranked WHERE ranked.id = e.id AND ranked.rn > 1"
    ))
    bind.execute(sa.text(
        "UPDATE usage_events SET idempotency_key = CASE "
        "WHEN event_type IN ('ai_run', 'ticket_created') AND resource_id IS NOT NULL "
        "THEN event_type || ':' || resource_id "
        "ELSE 'legacy:' || id END WHERE idempotency_key IS NULL"
    ))
    log.info("usage_events: marked %d duplicate ai_run/ticket_created events non-billable (kept, key duplicate:<id>)", duplicates)
    # (ticket_created rows exist only after a downgrade/re-upgrade; they keep ticket_created:<id>.)

    negative_costs = _scalar("SELECT count(*) FROM usage_events WHERE cost_usd < 0")
    bind.execute(sa.text("UPDATE usage_events SET cost_usd = NULL, cost_status = 'unpriced' WHERE cost_usd < 0"))
    bind.execute(sa.text(
        "UPDATE usage_events SET cost_status = CASE WHEN cost_usd IS NULL THEN 'unpriced' ELSE 'priced' END "
        "WHERE event_type = 'ai_run' AND cost_status IS NULL"
    ))
    op.alter_column("usage_events", "cost_usd", type_=sa.Numeric(12, 6), existing_nullable=True,
                    postgresql_using="round(cost_usd::numeric, 6)")
    log.info("usage_events: %d negative legacy costs set to NULL (cost_status unpriced)", negative_costs)

    op.alter_column("usage_events", "period", nullable=False)
    op.alter_column("usage_events", "idempotency_key", nullable=False)
    op.create_unique_constraint("uq_usage_events_org_type_key", "usage_events",
                                ["organization_id", "event_type", "idempotency_key"])
    op.create_index("ix_usage_events_org_period", "usage_events", ["organization_id", "period"])
    op.create_check_constraint("ck_usage_events_environment", "usage_events",
                               "environment IN ('test', 'production')")
    op.create_check_constraint(
        "ck_usage_events_non_negative", "usage_events",
        "(prompt_tokens IS NULL OR prompt_tokens >= 0) AND (completion_tokens IS NULL OR completion_tokens >= 0) "
        "AND (cost_usd IS NULL OR cost_usd >= 0)",
    )
    op.create_check_constraint("ck_usage_events_cost_status", "usage_events",
                               "cost_status IS NULL OR cost_status IN ('priced', 'unpriced')")

    # Ledger rows for existing tickets (usage_records totals are NOT changed here).
    backfilled = _scalar(
        "WITH ins AS (INSERT INTO usage_events (id, organization_id, event_type, resource_id, environment, billable, "
        "period, idempotency_key, metadata, created_at) "
        f"SELECT {_NEW_ID.format(col='t.id')}, t.organization_id, 'ticket_created', t.id, "
        "CASE WHEN t.environment = 'test' THEN 'test' ELSE 'production' END, "
        "COALESCE(t.environment, 'production') <> 'test', to_char(t.created_at, 'YYYY-MM'), "
        "'ticket_created:' || t.id, '{\"backfilled\": true}'::json, t.created_at "
        "FROM tickets t WHERE t.organization_id IS NOT NULL "
        "ON CONFLICT (organization_id, event_type, idempotency_key) DO NOTHING RETURNING 1) "
        "SELECT count(*) FROM ins"
    )
    log.info("usage_events: backfilled %d ticket_created events", backfilled)

    # ── usage_records ────────────────────────────────────────────────────────
    op.alter_column("usage_records", "llm_cost_usd", type_=sa.Numeric(12, 6), existing_nullable=False,
                    postgresql_using="round(llm_cost_usd::numeric, 6)", server_default=sa.text("0"))
    negative_records = _scalar(f"SELECT count(*) FROM usage_records WHERE NOT ({RECORD_CHECK})")
    if negative_records:
        bind.execute(sa.text(
            f"ALTER TABLE usage_records ADD CONSTRAINT ck_usage_records_non_negative CHECK ({RECORD_CHECK}) NOT VALID"
        ))
        log.warning("usage_records: %d rows hold negative values; CHECK added NOT VALID, run reconciliation",
                    negative_records)
    else:
        op.create_check_constraint("ck_usage_records_non_negative", "usage_records", RECORD_CHECK)

    # ── api_request_logs ─────────────────────────────────────────────────────
    op.add_column("api_request_logs", sa.Column("billable", sa.Boolean(), nullable=False,
                                                server_default=sa.text("false")))
    billable = _scalar(
        "WITH upd AS (UPDATE api_request_logs SET billable = true "
        "WHERE COALESCE(environment, 'production') = 'production' AND status_code < 500 AND status_code <> 429 "
        "RETURNING 1) SELECT count(*) FROM upd"
    )
    op.create_index("ix_api_request_logs_org_billable_created", "api_request_logs",
                    ["organization_id", "billable", "created_at"])
    log.info("api_request_logs: %d requests marked billable", billable)

    # ── model_prices ─────────────────────────────────────────────────────────
    prices = op.create_table(
        "model_prices",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("model", sa.String(100), nullable=False),
        sa.Column("input_per_1m", sa.Numeric(12, 6), nullable=False),
        sa.Column("output_per_1m", sa.Numeric(12, 6), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False, server_default=sa.text("'USD'")),
        sa.Column("effective_from", sa.DateTime(), nullable=False),
        sa.Column("effective_to", sa.DateTime(), nullable=True),
        sa.Column("source", sa.Text(), nullable=True),
        sa.Column("created_by", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("model", "effective_from", name="uq_model_prices_model_from"),
        sa.CheckConstraint("input_per_1m >= 0 AND output_per_1m >= 0", name="ck_model_prices_non_negative"),
        sa.CheckConstraint("effective_to IS NULL OR effective_to > effective_from", name="ck_model_prices_window"),
    )
    now = datetime.utcnow().replace(microsecond=0)
    op.bulk_insert(prices, [
        {"id": f"PRC-SEED{i:04d}", "model": model, "input_per_1m": inp, "output_per_1m": out, "currency": "USD",
         "effective_from": datetime(2026, 6, 1), "effective_to": None, "source": PRICING_SOURCE_URL,
         "created_by": "migration:f4a5b6c7d8e9", "created_at": now}
        for i, (model, inp, out) in enumerate(SEED_PRICES, start=1)
    ])

    # ── organization_settings ────────────────────────────────────────────────
    op.add_column("organization_settings", sa.Column("monthly_api_request_limit", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column("organization_settings", "monthly_api_request_limit")
    op.drop_table("model_prices")

    op.drop_index("ix_api_request_logs_org_billable_created", table_name="api_request_logs")
    op.drop_column("api_request_logs", "billable")

    op.drop_constraint("ck_usage_records_non_negative", "usage_records", type_="check")
    op.alter_column("usage_records", "llm_cost_usd", type_=sa.Float(), existing_nullable=False,
                    postgresql_using="llm_cost_usd::double precision", server_default=sa.text("0.0"))

    op.drop_constraint("ck_usage_events_cost_status", "usage_events", type_="check")
    op.drop_constraint("ck_usage_events_non_negative", "usage_events", type_="check")
    op.drop_constraint("ck_usage_events_environment", "usage_events", type_="check")
    op.drop_index("ix_usage_events_org_period", table_name="usage_events")
    op.drop_constraint("uq_usage_events_org_type_key", "usage_events", type_="unique")
    op.alter_column("usage_events", "cost_usd", type_=sa.Float(), existing_nullable=True,
                    postgresql_using="cost_usd::double precision")
    for column in ("cost_status", "idempotency_key", "period", "billable", "environment"):
        op.drop_column("usage_events", column)
