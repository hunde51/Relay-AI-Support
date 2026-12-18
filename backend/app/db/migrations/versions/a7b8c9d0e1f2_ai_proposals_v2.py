"""AI proposals v2: versions and outcome on runs; proposal lifecycle fields; tenant on every AI table

Revision ID: a7b8c9d0e1f2
Revises: f6b7c8d9e0a1
Create Date: 2026-12-18 18:00:00.000000

Doc 29 (LangGraph rebuild, phase P7), "migration B" in docs/recovery/langgraph-all.md §20.2;
decisions D6 (evolve ``ai_suggested_actions`` in place, existing status values kept) and D7.

``ai_runs``: graph_version, prompt_version, policy_version, context_cursor_message_id,
thought_tokens, duration_ms, outcome (JSON: reason codes, evidence ids and scores, validation and
error codes; never text).

``ai_suggested_actions``: organization_id (NOT NULL, backfilled from the run), environment
(backfilled from the ticket), proposal_type (backfilled from action_type where it maps),
approval_reasons, context_cursor_message_id, context_ticket_status, expires_at, revision,
parent_id, superseded_by_id, decision_mode, executed_by_user_id, executed_at, execution_result,
error_code, policy_version, prompt_version, model_name; CHECK on approval_status; index
(organization_id, approval_status, created_at).

``ai_steps``, ``ai_tool_calls``, ``ai_responses``: organization_id (NOT NULL, backfilled from the
run); ``ai_steps`` also attempt and duration_ms.

Rows whose run no longer exists cannot be attributed to a tenant; they would block NOT NULL and
are counted and deleted (0 in the dev database on 2026-12-18).

Downgrade drops everything added. The data is not otherwise changed, so it is lossless for the
columns that existed before.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "a7b8c9d0e1f2"
down_revision: Union[str, None] = "f6b7c8d9e0a1"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

PROPOSAL_STATUSES = ("'pending', 'approved', 'executing', 'executed', 'rejected', 'expired', 'superseded', "
                     "'stale', 'canceled', 'failed'")
# v1 action types (and tool-API action names) → v2 proposal types. Others stay NULL.
PROPOSAL_TYPE_OF = {
    "draft_only": "customer_reply", "resolve": "customer_reply", "send_customer_reply": "customer_reply",
    "ask_customer": "clarifying_question",
    "escalate": "escalation",
    "add_internal_note": "internal_note", "create_internal_note": "internal_note",
    "no_action": "no_action",
}
CHILD_TABLES = ("ai_steps", "ai_tool_calls", "ai_responses", "ai_suggested_actions")


def upgrade() -> None:
    bind = op.get_bind()

    with op.batch_alter_table("ai_runs") as batch:
        batch.add_column(sa.Column("graph_version", sa.String(32), nullable=True))
        batch.add_column(sa.Column("prompt_version", sa.String(255), nullable=True))
        batch.add_column(sa.Column("policy_version", sa.String(32), nullable=True))
        batch.add_column(sa.Column("context_cursor_message_id", sa.String(), nullable=True))
        batch.add_column(sa.Column("thought_tokens", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("duration_ms", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("outcome", sa.JSON(), nullable=True))

    # Tenant columns, nullable first, then backfilled.
    for table in CHILD_TABLES:
        with op.batch_alter_table(table) as batch:
            batch.add_column(sa.Column("organization_id", sa.String(), nullable=True))
    for table in CHILD_TABLES:
        orphans = bind.execute(sa.text(
            f"SELECT count(*) FROM {table} t WHERE NOT EXISTS (SELECT 1 FROM ai_runs r WHERE r.id = t.ai_run_id)"
        )).scalar_one()
        if orphans:
            if table == "ai_steps":
                bind.execute(sa.text("DELETE FROM ai_tool_calls WHERE step_id IN (SELECT id FROM ai_steps s WHERE "
                                     "NOT EXISTS (SELECT 1 FROM ai_runs r WHERE r.id = s.ai_run_id))"))
            bind.execute(sa.text(
                f"DELETE FROM {table} WHERE NOT EXISTS (SELECT 1 FROM ai_runs r WHERE r.id = {table}.ai_run_id)"))
            print(f"migration a7b8c9d0e1f2: deleted {orphans} {table} rows without a run")
        bind.execute(sa.text(
            f"UPDATE {table} SET organization_id = (SELECT r.organization_id FROM ai_runs r WHERE r.id = {table}.ai_run_id)"
        ))

    with op.batch_alter_table("ai_steps") as batch:
        batch.add_column(sa.Column("attempt", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("duration_ms", sa.Integer(), nullable=True))

    with op.batch_alter_table("ai_suggested_actions") as batch:
        batch.add_column(sa.Column("environment", sa.String(16), server_default="production", nullable=False))
        batch.add_column(sa.Column("proposal_type", sa.String(32), nullable=True))
        batch.add_column(sa.Column("approval_reasons", sa.JSON(), nullable=True))
        batch.add_column(sa.Column("context_cursor_message_id", sa.String(), nullable=True))
        batch.add_column(sa.Column("context_ticket_status", sa.String(32), nullable=True))
        batch.add_column(sa.Column("expires_at", sa.DateTime(), nullable=True))
        batch.add_column(sa.Column("revision", sa.Integer(), server_default="1", nullable=False))
        batch.add_column(sa.Column("parent_id", sa.String(), nullable=True))
        batch.add_column(sa.Column("superseded_by_id", sa.String(), nullable=True))
        batch.add_column(sa.Column("decision_mode", sa.String(16), nullable=True))
        batch.add_column(sa.Column("executed_by_user_id", sa.String(), nullable=True))
        batch.add_column(sa.Column("executed_at", sa.DateTime(), nullable=True))
        batch.add_column(sa.Column("execution_result", sa.JSON(), nullable=True))
        batch.add_column(sa.Column("error_code", sa.String(64), nullable=True))
        batch.add_column(sa.Column("policy_version", sa.String(32), nullable=True))
        batch.add_column(sa.Column("prompt_version", sa.String(64), nullable=True))
        batch.add_column(sa.Column("model_name", sa.String(), nullable=True))

    bind.execute(sa.text(
        "UPDATE ai_suggested_actions SET environment = COALESCE("
        "(SELECT t.environment FROM tickets t WHERE t.id = ai_suggested_actions.ticket_id), 'production')"
    ))
    for action_type, proposal_type in PROPOSAL_TYPE_OF.items():
        bind.execute(sa.text("UPDATE ai_suggested_actions SET proposal_type = :p WHERE action_type = :a"),
                     {"p": proposal_type, "a": action_type})

    for table in CHILD_TABLES:
        with op.batch_alter_table(table) as batch:
            batch.alter_column("organization_id", existing_type=sa.String(), nullable=False)
            batch.create_foreign_key(f"fk_{table}_organization_id", "organizations", ["organization_id"], ["id"])
            batch.create_index(f"ix_{table}_organization_id", ["organization_id"])

    with op.batch_alter_table("ai_suggested_actions") as batch:
        batch.create_foreign_key("fk_ai_suggested_actions_parent_id", "ai_suggested_actions", ["parent_id"], ["id"])
        batch.create_foreign_key("fk_ai_suggested_actions_superseded_by_id", "ai_suggested_actions",
                                 ["superseded_by_id"], ["id"])
        batch.create_foreign_key("fk_ai_suggested_actions_executed_by_user_id", "users", ["executed_by_user_id"], ["id"])
        batch.create_check_constraint("ck_ai_suggested_actions_status", f"approval_status IN ({PROPOSAL_STATUSES})")
        batch.create_index("ix_ai_suggested_actions_org_status_created",
                           ["organization_id", "approval_status", "created_at"])


def downgrade() -> None:
    with op.batch_alter_table("ai_suggested_actions") as batch:
        batch.drop_index("ix_ai_suggested_actions_org_status_created")
        batch.drop_constraint("ck_ai_suggested_actions_status", type_="check")
        batch.drop_constraint("fk_ai_suggested_actions_executed_by_user_id", type_="foreignkey")
        batch.drop_constraint("fk_ai_suggested_actions_superseded_by_id", type_="foreignkey")
        batch.drop_constraint("fk_ai_suggested_actions_parent_id", type_="foreignkey")
        for column in ("model_name", "prompt_version", "policy_version", "error_code", "execution_result",
                       "executed_at", "executed_by_user_id", "decision_mode", "superseded_by_id", "parent_id",
                       "revision", "expires_at", "context_ticket_status", "context_cursor_message_id",
                       "approval_reasons", "proposal_type", "environment"):
            batch.drop_column(column)
    with op.batch_alter_table("ai_steps") as batch:
        batch.drop_column("duration_ms")
        batch.drop_column("attempt")
    for table in CHILD_TABLES:
        with op.batch_alter_table(table) as batch:
            batch.drop_index(f"ix_{table}_organization_id")
            batch.drop_constraint(f"fk_{table}_organization_id", type_="foreignkey")
            batch.drop_column("organization_id")
    with op.batch_alter_table("ai_runs") as batch:
        for column in ("outcome", "duration_ms", "thought_tokens", "context_cursor_message_id", "policy_version",
                       "prompt_version", "graph_version"):
            batch.drop_column(column)
