"""Tickets: controlled vocabularies, SLA backfill, idempotency keys, delivery status

Revision ID: e2f3a4b5c6d7
Revises: d1e2f3a4b5c6
Create Date: 2026-12-14 23:00:00.000000

Doc 14. No row is deleted.

1. Normalise existing values before adding CHECK constraints:
   - status/priority/category/source: trimmed + lowercased when that gives a
     known value; anything else → open / medium / general / manual.
   - ticket_messages.sender_type: unknown → agent when sender_user_id is set,
     otherwise system.
   - resolved_at / closed_at: filled from updated_at where the status needs
     them (resolved: resolved_at; closed: both); cleared on open, in-progress
     and waiting tickets (the state machine keeps them consistent from now on).
2. CHECK constraints on tickets.status, priority, category, source and
   ticket_messages.sender_type.
3. tickets.sla_due_at backfilled where empty: created_at + 4/24/72/120 h for
   critical/high/medium/low.
4. ticket_messages.delivery_status (new, nullable).
5. ticket_idempotency_keys (new) — Idempotency-Key replays, kept 24 h.
6. Index (organization_id, status) on tickets.

Downgrade drops what the upgrade added (constraints, column, table, index);
normalised values and backfilled timestamps stay (they are valid in the old
schema too).
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "e2f3a4b5c6d7"
down_revision: Union[str, None] = "d1e2f3a4b5c6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

STATUSES = ("open", "in_progress", "waiting_on_customer", "resolved", "closed")
PRIORITIES = ("low", "medium", "high", "critical")
CATEGORIES = ("billing", "technical", "general", "account")
SOURCES = ("manual", "api", "widget", "email_gmail", "email_outlook")
SENDER_TYPES = ("agent", "customer", "ai", "system")


def _in(values: tuple[str, ...]) -> str:
    return "(" + ", ".join(f"'{v}'" for v in values) + ")"


def _normalise(table: str, column: str, allowed: tuple[str, ...], fallback: str) -> None:
    op.execute(
        f"UPDATE {table} SET {column} = lower(trim({column})) "
        f"WHERE {column} NOT IN {_in(allowed)} AND lower(trim({column})) IN {_in(allowed)}"
    )
    op.execute(f"UPDATE {table} SET {column} = '{fallback}' WHERE {column} IS NULL OR {column} NOT IN {_in(allowed)}")


def upgrade() -> None:
    # 1. normalise
    _normalise("tickets", "status", STATUSES, "open")
    _normalise("tickets", "priority", PRIORITIES, "medium")
    _normalise("tickets", "category", CATEGORIES, "general")
    _normalise("tickets", "source", SOURCES, "manual")
    op.execute(
        f"UPDATE ticket_messages SET sender_type = lower(trim(sender_type)) "
        f"WHERE sender_type NOT IN {_in(SENDER_TYPES)} AND lower(trim(sender_type)) IN {_in(SENDER_TYPES)}"
    )
    op.execute(
        f"UPDATE ticket_messages SET sender_type = CASE WHEN sender_user_id IS NOT NULL "
        f"THEN 'agent' ELSE 'system' END WHERE sender_type IS NULL OR sender_type NOT IN {_in(SENDER_TYPES)}"
    )
    op.execute(
        "UPDATE tickets SET resolved_at = updated_at "
        "WHERE status IN ('resolved', 'closed') AND resolved_at IS NULL"
    )
    op.execute("UPDATE tickets SET closed_at = updated_at WHERE status = 'closed' AND closed_at IS NULL")
    op.execute("UPDATE tickets SET closed_at = NULL WHERE status <> 'closed' AND closed_at IS NOT NULL")
    op.execute(
        "UPDATE tickets SET resolved_at = NULL "
        "WHERE status NOT IN ('resolved', 'closed') AND resolved_at IS NOT NULL"
    )

    # 2. constraints
    op.create_check_constraint("ck_tickets_status", "tickets", f"status IN {_in(STATUSES)}")
    op.create_check_constraint("ck_tickets_priority", "tickets", f"priority IN {_in(PRIORITIES)}")
    op.create_check_constraint("ck_tickets_category", "tickets", f"category IN {_in(CATEGORIES)}")
    op.create_check_constraint("ck_tickets_source", "tickets", f"source IN {_in(SOURCES)}")
    op.create_check_constraint(
        "ck_ticket_messages_sender_type", "ticket_messages", f"sender_type IN {_in(SENDER_TYPES)}"
    )

    # 3. SLA backfill
    op.execute(
        "UPDATE tickets SET sla_due_at = created_at + (CASE priority "
        "WHEN 'critical' THEN 4 WHEN 'high' THEN 24 WHEN 'low' THEN 120 ELSE 72 END) "
        "* interval '1 hour' WHERE sla_due_at IS NULL"
    )

    # 4. delivery status
    op.add_column("ticket_messages", sa.Column("delivery_status", sa.String(), nullable=True))

    # 5. idempotency keys
    op.create_table(
        "ticket_idempotency_keys",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("organization_id", sa.String(), sa.ForeignKey("organizations.id"), nullable=False),
        sa.Column("environment", sa.String(), nullable=False),
        sa.Column("key", sa.String(length=255), nullable=False),
        sa.Column("request_hash", sa.String(length=64), nullable=False),
        sa.Column("ticket_id", sa.String(), sa.ForeignKey("tickets.id"), nullable=False),
        sa.Column("api_key_id", sa.String(), nullable=True),
        sa.Column("user_id", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint(
            "organization_id", "environment", "key", name="uq_ticket_idempotency_keys_scope_key"
        ),
    )
    op.create_index("ix_ticket_idempotency_keys_created_at", "ticket_idempotency_keys", ["created_at"])

    # 6. index
    op.execute("CREATE INDEX IF NOT EXISTS ix_tickets_org_status ON tickets (organization_id, status)")


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_tickets_org_status")
    op.drop_index("ix_ticket_idempotency_keys_created_at", table_name="ticket_idempotency_keys")
    op.drop_table("ticket_idempotency_keys")
    op.drop_column("ticket_messages", "delivery_status")
    op.drop_constraint("ck_ticket_messages_sender_type", "ticket_messages", type_="check")
    op.drop_constraint("ck_tickets_source", "tickets", type_="check")
    op.drop_constraint("ck_tickets_category", "tickets", type_="check")
    op.drop_constraint("ck_tickets_priority", "tickets", type_="check")
    op.drop_constraint("ck_tickets_status", "tickets", type_="check")
