"""AI run lifecycle: claim, lease, retries, one active run per ticket

Revision ID: f6b7c8d9e0a1
Revises: e9f0a1b2c3d4
Create Date: 2026-12-18 12:00:00.000000

Doc 24 (LangGraph rebuild, phase P2), "migration A" in docs/recovery/langgraph-all.md §20.2.

Columns on ``ai_runs``: attempt, max_attempts, lease_expires_at, available_at, trigger,
requested_by_user_id, idempotency_key, rerun_requested, error_code, canceled_at.

Data step (before the unique index): active runs (``queued`` / ``running``) that are older than
10 minutes, or that are not the newest active run of their ticket, can never finish — their
broker message is gone. They become ``failed`` with ``error_code='reaped_on_migration'`` and
their monthly AI-run reservation is given back (``usage_records.ai_runs_executed`` − 1 per run,
``ai_runs.quota_period`` cleared), exactly as ``usage_service.release_ai_run`` does.

Constraints: CHECK on ``status``; partial unique index ``uq_ai_runs_one_active_per_ticket``;
partial unique index on (organization_id, idempotency_key); index (status, lease_expires_at).

Downgrade drops the constraints and columns. The data step is not undone (the runs stay failed).
"""
from datetime import datetime, timedelta, timezone
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "f6b7c8d9e0a1"
down_revision: Union[str, None] = "e9f0a1b2c3d4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

STATUSES = "'queued', 'running', 'completed', 'needs_review', 'no_action', 'skipped', 'failed', 'canceled'"
ACTIVE = "status IN ('queued', 'running')"


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _reap_stuck_runs(bind) -> int:
    now = _utcnow()
    rows = bind.execute(sa.text(
        "SELECT id, ticket_id, organization_id, quota_period, created_at FROM ai_runs "
        f"WHERE {ACTIVE} ORDER BY ticket_id, created_at DESC, id DESC"
    )).all()
    stale, newest_seen = [], set()
    for run_id, ticket_id, org_id, period, created_at in rows:
        is_newest = ticket_id not in newest_seen
        newest_seen.add(ticket_id)
        if not is_newest or created_at < now - timedelta(minutes=10):
            stale.append((run_id, org_id, period))
    for run_id, org_id, period in stale:
        if period is not None:
            bind.execute(sa.text(
                "UPDATE usage_records SET ai_runs_executed = ai_runs_executed - 1, updated_at = :now "
                "WHERE organization_id = :org AND period = :period AND ai_runs_executed > 0"
            ), {"now": now, "org": org_id, "period": period})
        bind.execute(sa.text(
            "UPDATE ai_runs SET status = 'failed', error_code = 'reaped_on_migration', "
            "error = 'ai_run_failed: the run never started and was cleared by a migration.', "
            "completed_at = :now, quota_period = NULL WHERE id = :id"
        ), {"now": now, "id": run_id})
    return len(stale)


def upgrade() -> None:
    with op.batch_alter_table("ai_runs") as batch:
        batch.add_column(sa.Column("attempt", sa.Integer(), server_default="0", nullable=False))
        batch.add_column(sa.Column("max_attempts", sa.Integer(), server_default="3", nullable=False))
        batch.add_column(sa.Column("lease_expires_at", sa.DateTime(), nullable=True))
        batch.add_column(sa.Column("available_at", sa.DateTime(), nullable=True))
        batch.add_column(sa.Column("trigger", sa.String(32), server_default="manual", nullable=False))
        batch.add_column(sa.Column("requested_by_user_id", sa.String(), nullable=True))
        batch.add_column(sa.Column("idempotency_key", sa.String(255), nullable=True))
        batch.add_column(sa.Column("rerun_requested", sa.Boolean(), server_default=sa.false(), nullable=False))
        batch.add_column(sa.Column("error_code", sa.String(64), nullable=True))
        batch.add_column(sa.Column("canceled_at", sa.DateTime(), nullable=True))
        batch.create_foreign_key("fk_ai_runs_requested_by_user_id", "users", ["requested_by_user_id"], ["id"])

    reaped = _reap_stuck_runs(op.get_bind())
    print(f"[f6b7c8d9e0a1] stuck AI runs failed and released: {reaped}")

    with op.batch_alter_table("ai_runs") as batch:
        batch.create_check_constraint("ck_ai_runs_status", f"status IN ({STATUSES})")
    op.create_index("ix_ai_runs_status_lease", "ai_runs", ["status", "lease_expires_at"])
    op.create_index("uq_ai_runs_one_active_per_ticket", "ai_runs", ["ticket_id"], unique=True,
                    postgresql_where=sa.text(ACTIVE), sqlite_where=sa.text(ACTIVE))
    op.create_index("uq_ai_runs_org_idempotency_key", "ai_runs", ["organization_id", "idempotency_key"],
                    unique=True, postgresql_where=sa.text("idempotency_key IS NOT NULL"),
                    sqlite_where=sa.text("idempotency_key IS NOT NULL"))


def downgrade() -> None:
    op.drop_index("uq_ai_runs_org_idempotency_key", table_name="ai_runs")
    op.drop_index("uq_ai_runs_one_active_per_ticket", table_name="ai_runs")
    op.drop_index("ix_ai_runs_status_lease", table_name="ai_runs")
    with op.batch_alter_table("ai_runs") as batch:
        batch.drop_constraint("ck_ai_runs_status", type_="check")
        batch.drop_constraint("fk_ai_runs_requested_by_user_id", type_="foreignkey")
        for column in ("canceled_at", "error_code", "rerun_requested", "idempotency_key",
                       "requested_by_user_id", "trigger", "available_at", "lease_expires_at",
                       "max_attempts", "attempt"):
            batch.drop_column(column)
