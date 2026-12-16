"""Billing, plans and limits: billing source, Stripe state and events, AI-run limit, usage alerts,
quota-blocked emails

Revision ID: c7d8e9f0a1b2
Revises: b6c7d8e9f0a1
Create Date: 2026-12-15 22:00:00.000000

Doc 19. No row is deleted; plans, overrides and caps are unchanged.

organizations
  - billing_source (manual | stripe, NOT NULL, default manual: every existing organization is
    manual, so Stripe can't change any of them until it is linked by a checkout or the platform).
  - stripe_customer_id (unique, nullable), stripe_subscription_id, subscription_status (CHECK),
    current_period_end, trial_end, grace_until, billing_state_at.
organization_settings
  - monthly_ai_run_limit (platform override; plan defaults live in billing_service.PLAN_LIMITS).
ai_runs
  - quota_period: the period whose AI-run unit the run reserved at start (NULL = none).
stripe_events (new)
  - one row per verified Stripe event: unique event_id, status (CHECK), error_code, payload;
    indexes on organization_id and received_at (90-day retention by maintenance).
usage_alerts (new)
  - one row per (organization, period, metric, threshold): each alert fires once per period.
email_messages
  - quota_blocked (NOT NULL, default false) + index (quota_blocked, created_at). Existing rows
    stay false: inbound emails refused by the ticket limit used to be stored with ticket_id NULL,
    which is also how emails skipped for an invalid sender were stored, so they can't be told
    apart (the count of such rows is logged).

Downgrade drops everything above (Stripe links, events, alerts, AI-run overrides and the
quota_blocked flags are lost).
"""
import logging

import sqlalchemy as sa
from alembic import op

revision = "c7d8e9f0a1b2"
down_revision = "b6c7d8e9f0a1"
branch_labels = None
depends_on = None

log = logging.getLogger("alembic.runtime.migration")

SUBSCRIPTION_STATUSES = ("trialing", "active", "past_due", "unpaid", "canceled", "incomplete",
                         "incomplete_expired", "paused")
EVENT_STATUSES = ("received", "processed", "duplicate", "stale", "ignored_manual", "ignored_unhandled", "failed")


def _in(values) -> str:
    return ",".join(f"'{v}'" for v in values)


def upgrade() -> None:
    # ── organizations ────────────────────────────────────────────────────────
    op.add_column("organizations", sa.Column("billing_source", sa.String(16), nullable=False,
                                             server_default="manual"))
    for name, col in (
        ("stripe_customer_id", sa.String(255)),
        ("stripe_subscription_id", sa.String(255)),
        ("subscription_status", sa.String(32)),
        ("current_period_end", sa.DateTime()),
        ("trial_end", sa.DateTime()),
        ("grace_until", sa.DateTime()),
        ("billing_state_at", sa.DateTime()),
    ):
        op.add_column("organizations", sa.Column(name, col, nullable=True))
    op.create_unique_constraint("uq_organizations_stripe_customer_id", "organizations", ["stripe_customer_id"])
    op.create_check_constraint("ck_organizations_billing_source", "organizations",
                               "billing_source IN ('manual','stripe')")
    op.create_check_constraint(
        "ck_organizations_subscription_status", "organizations",
        f"subscription_status IS NULL OR subscription_status IN ({_in(SUBSCRIPTION_STATUSES)})",
    )

    # ── limits and AI-run reservations ───────────────────────────────────────
    op.add_column("organization_settings", sa.Column("monthly_ai_run_limit", sa.Integer(), nullable=True))
    op.add_column("ai_runs", sa.Column("quota_period", sa.String(7), nullable=True))

    # ── stripe_events ────────────────────────────────────────────────────────
    op.create_table(
        "stripe_events",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("event_id", sa.String(255), nullable=False),
        sa.Column("type", sa.String(128), nullable=False),
        sa.Column("stripe_created_at", sa.DateTime(), nullable=True),
        sa.Column("organization_id", sa.String(), sa.ForeignKey("organizations.id"), nullable=True),
        sa.Column("received_at", sa.DateTime(), nullable=False),
        sa.Column("processed_at", sa.DateTime(), nullable=True),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("error_code", sa.String(64), nullable=True),
        sa.Column("payload", sa.JSON(), nullable=True),
        sa.UniqueConstraint("event_id", name="uq_stripe_events_event_id"),
        sa.CheckConstraint(f"status IN ({_in(EVENT_STATUSES)})", name="ck_stripe_events_status"),
    )
    op.create_index("ix_stripe_events_organization_id", "stripe_events", ["organization_id"])
    op.create_index("ix_stripe_events_received_at", "stripe_events", ["received_at"])

    # ── usage_alerts ─────────────────────────────────────────────────────────
    op.create_table(
        "usage_alerts",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("organization_id", sa.String(), sa.ForeignKey("organizations.id"), nullable=False),
        sa.Column("period", sa.String(7), nullable=False),
        sa.Column("metric", sa.String(32), nullable=False),
        sa.Column("threshold", sa.String(32), nullable=False),
        sa.Column("used", sa.Float(), nullable=True),
        sa.Column("limit_value", sa.Float(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("organization_id", "period", "metric", "threshold", name="uq_usage_alerts_once"),
    )
    op.create_index("ix_usage_alerts_metric_period", "usage_alerts", ["metric", "period"])

    # ── email_messages ───────────────────────────────────────────────────────
    op.add_column("email_messages", sa.Column("quota_blocked", sa.Boolean(), nullable=False,
                                              server_default=sa.false()))
    op.create_index("ix_email_messages_quota_blocked", "email_messages", ["quota_blocked", "created_at"])

    bind = op.get_bind()
    orgs = bind.execute(sa.text("SELECT count(*) FROM organizations")).scalar()
    unlinked = bind.execute(sa.text(
        "SELECT count(*) FROM email_messages WHERE ticket_id IS NULL AND direction = 'inbound'"
    )).scalar()
    log.info("doc 19: organizations billing_source=manual: %s; inbound emails without a ticket left "
             "unflagged (cause not recorded): %s", orgs, unlinked)


def downgrade() -> None:
    op.drop_index("ix_email_messages_quota_blocked", table_name="email_messages")
    op.drop_column("email_messages", "quota_blocked")
    op.drop_index("ix_usage_alerts_metric_period", table_name="usage_alerts")
    op.drop_table("usage_alerts")
    op.drop_index("ix_stripe_events_received_at", table_name="stripe_events")
    op.drop_index("ix_stripe_events_organization_id", table_name="stripe_events")
    op.drop_table("stripe_events")
    op.drop_column("ai_runs", "quota_period")
    op.drop_column("organization_settings", "monthly_ai_run_limit")
    op.drop_constraint("ck_organizations_subscription_status", "organizations", type_="check")
    op.drop_constraint("ck_organizations_billing_source", "organizations", type_="check")
    op.drop_constraint("uq_organizations_stripe_customer_id", "organizations", type_="unique")
    for name in ("billing_state_at", "grace_until", "trial_end", "current_period_end", "subscription_status",
                 "stripe_subscription_id", "stripe_customer_id", "billing_source"):
        op.drop_column("organizations", name)
