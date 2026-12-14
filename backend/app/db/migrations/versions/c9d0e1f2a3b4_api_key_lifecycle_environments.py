"""API key lifecycle + test/production data environments

Revision ID: c9d0e1f2a3b4
Revises: b8c9d0e1f2a3
Create Date: 2026-12-14 18:00:00.000000

1. api_keys
   * rotation columns: rotation_deadline, replaced_by_key_id, rotated_from_key_id
   * expires_at becomes mandatory. Existing keys keep working: a key without
     an expiry gets (migration time + maximum lifetime for its environment:
     365 d production / 90 d test); a key whose expiry lies beyond that
     maximum is capped to it. Nothing is revoked.
   * environment restricted to ('test', 'production'); an unexpected value
     becomes 'test' (the less privileged environment).
2. tickets.environment, knowledge_documents.environment (default
   'production'; every existing row is production data).
3. knowledge_documents: duplicate-content constraint is now per
   (organization, environment, checksum) so the same file can exist in both
   environments.

Downgrade restores the previous schema. It refuses (changing nothing) when
test-environment tickets or documents exist, because the old schema cannot
tell them apart from production data. Expiry values set by the upgrade are
kept (a past NULL is not recorded).
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "c9d0e1f2a3b4"
down_revision: Union[str, None] = "b8c9d0e1f2a3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

ENVS_SQL = "('test', 'production')"
NOW_UTC = "(now() AT TIME ZONE 'utc')"


def upgrade() -> None:
    # ── 1. api_keys ────────────────────────────────────────────────────────
    op.add_column("api_keys", sa.Column("rotation_deadline", sa.DateTime(), nullable=True))
    op.add_column("api_keys", sa.Column("replaced_by_key_id", sa.String(), nullable=True))
    op.add_column("api_keys", sa.Column("rotated_from_key_id", sa.String(), nullable=True))
    op.create_foreign_key("fk_api_keys_replaced_by_key_id", "api_keys", "api_keys",
                          ["replaced_by_key_id"], ["id"])
    op.create_foreign_key("fk_api_keys_rotated_from_key_id", "api_keys", "api_keys",
                          ["rotated_from_key_id"], ["id"])

    op.execute(f"UPDATE api_keys SET environment = 'test' WHERE environment IS NULL OR environment NOT IN {ENVS_SQL}")
    op.create_check_constraint("ck_api_keys_environment", "api_keys", f"environment IN {ENVS_SQL}")
    op.create_index("ix_api_keys_org_environment", "api_keys", ["organization_id", "environment"])

    for env, days in (("production", 365), ("test", 90)):
        cap = f"{NOW_UTC} + interval '{days} days'"
        op.execute(
            f"UPDATE api_keys SET expires_at = {cap} "
            f"WHERE environment = '{env}' AND (expires_at IS NULL OR expires_at > {cap})"
        )
    op.alter_column("api_keys", "expires_at", existing_type=sa.DateTime(), nullable=False)

    # ── 2. data environments ──────────────────────────────────────────────
    for table in ("tickets", "knowledge_documents"):
        op.add_column(table, sa.Column("environment", sa.String(), nullable=False, server_default="production"))
        op.create_check_constraint(f"ck_{table}_environment", table, f"environment IN {ENVS_SQL}")
    op.create_index("ix_tickets_org_environment", "tickets", ["organization_id", "environment"])

    # ── 3. knowledge duplicate detection per environment ──────────────────
    op.drop_constraint("uq_knowledge_documents_org_checksum", "knowledge_documents", type_="unique")
    op.create_unique_constraint(
        "uq_knowledge_documents_org_env_checksum", "knowledge_documents",
        ["organization_id", "environment", "checksum"],
    )


def downgrade() -> None:
    conn = op.get_bind()
    test_rows = {
        table: conn.execute(sa.text(f"SELECT count(*) FROM {table} WHERE environment = 'test'")).scalar()
        for table in ("tickets", "knowledge_documents")
    }
    if any(test_rows.values()):
        raise RuntimeError(
            "Downgrade aborted: test-environment data exists "
            f"({', '.join(f'{t}={n}' for t, n in test_rows.items())}). The previous schema would "
            "silently turn it into production data. Delete or archive it first. No records were modified."
        )

    op.drop_constraint("uq_knowledge_documents_org_env_checksum", "knowledge_documents", type_="unique")
    op.create_unique_constraint(
        "uq_knowledge_documents_org_checksum", "knowledge_documents", ["organization_id", "checksum"]
    )
    op.drop_index("ix_tickets_org_environment", table_name="tickets")
    for table in ("tickets", "knowledge_documents"):
        op.drop_constraint(f"ck_{table}_environment", table, type_="check")
        op.drop_column(table, "environment")

    op.alter_column("api_keys", "expires_at", existing_type=sa.DateTime(), nullable=True)
    op.drop_index("ix_api_keys_org_environment", table_name="api_keys")
    op.drop_constraint("ck_api_keys_environment", "api_keys", type_="check")
    op.drop_constraint("fk_api_keys_rotated_from_key_id", "api_keys", type_="foreignkey")
    op.drop_constraint("fk_api_keys_replaced_by_key_id", "api_keys", type_="foreignkey")
    op.drop_column("api_keys", "rotated_from_key_id")
    op.drop_column("api_keys", "replaced_by_key_id")
    op.drop_column("api_keys", "rotation_deadline")
