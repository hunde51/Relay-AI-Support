"""Customers: environment, lifecycle status, normalised identity, partial unique indexes

Revision ID: f3a4b5c6d7e8
Revises: e2f3a4b5c6d7
Create Date: 2026-12-14 10:00:00.000000

Doc 15. No row is deleted.

1. New columns: environment (default production), status (default active),
   merged_into_id (FK customers), archived_at, erased_at.
2. Normalise: email trimmed + lowercased; external_id trimmed (empty → NULL);
   company trimmed (empty → NULL); a name of the form "Name <addr@x>" loses the
   address part, and an empty name (or one equal to the email) becomes the
   part of the email before "@".
3. Collisions created by normalisation are resolved without deleting rows:
   per (organization, environment, email) — then per external_id among the
   remaining live rows — the oldest customer is kept, the others become
   status='merged' with merged_into_id = kept, and their tickets.customer_id /
   ticket_messages.sender_customer_id move to the kept customer. Every merge is
   written to audit_logs (customer.merged_by_migration); counts are logged.
4. uq_customers_organization_email → partial unique index on
   (organization_id, environment, email) WHERE status not in (erased, merged).
5. Partial unique index on (organization_id, environment, external_id)
   WHERE external_id IS NOT NULL AND status IN (active, archived).
6. CHECK constraints (status, environment, merged_into_id only when merged) and
   an index on (organization_id, status).
7. API keys: customers:read / customers:write become grantable (doc 15). They
   are removed from existing keys' stored scopes (audit api_key.scopes_stripped)
   so no key silently gains access.

Downgrade restores uq_customers_organization_email and drops what the upgrade
added. It refuses (RuntimeError, nothing changed) when that would fail or lose
meaning: erased customers exist, or an email is used more than once in an
organization (across environments or by merged records). Normalised values stay;
stripped scopes are not restored.
"""
import json
import logging
import uuid
from datetime import datetime, timezone
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "f3a4b5c6d7e8"
down_revision: Union[str, None] = "e2f3a4b5c6d7"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

log = logging.getLogger("alembic.runtime.migration")

LIVE_EMAIL = "status <> 'erased' AND status <> 'merged'"
LIVE_EXTERNAL_ID = "external_id IS NOT NULL AND status IN ('active', 'archived')"
STRIPPED_SCOPES = ("customers:read", "customers:write")


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _audit(bind, org_id, action, resource_type, resource_id, metadata) -> None:
    bind.execute(
        sa.text(
            "INSERT INTO audit_logs (id, organization_id, actor_type, actor_user_id, action, resource_type,"
            " resource_id, metadata, created_at) VALUES (:id, :org, 'system', NULL, :action, :rtype, :rid,"
            " CAST(:meta AS JSON), :now)"
        ),
        {"id": f"AUD-{uuid.uuid4().hex[:12].upper()}", "org": org_id, "action": action, "rtype": resource_type,
         "rid": resource_id, "meta": json.dumps(metadata), "now": _now()},
    )


def _merge_duplicates(bind, partition: str, where: str) -> int:
    """Keep the oldest row per partition; merge the others into it. Returns the merge count."""
    pairs = bind.execute(sa.text(f"""
        SELECT id, keep_id, organization_id FROM (
            SELECT id, organization_id,
                   first_value(id) OVER (PARTITION BY {partition} ORDER BY created_at, id) AS keep_id
            FROM customers WHERE {where}
        ) ranked
        WHERE id <> keep_id
    """)).all()
    for source_id, keep_id, org_id in pairs:
        tickets = bind.execute(sa.text("UPDATE tickets SET customer_id = :k WHERE customer_id = :s"),
                               {"k": keep_id, "s": source_id}).rowcount
        messages = bind.execute(
            sa.text("UPDATE ticket_messages SET sender_customer_id = :k WHERE sender_customer_id = :s"),
            {"k": keep_id, "s": source_id}).rowcount
        bind.execute(sa.text("UPDATE customers SET merged_into_id = :k WHERE merged_into_id = :s"),
                     {"k": keep_id, "s": source_id})
        bind.execute(
            sa.text("UPDATE customers SET status = 'merged', merged_into_id = :k, updated_at = :now WHERE id = :s"),
            {"k": keep_id, "s": source_id, "now": _now()})
        _audit(bind, org_id, "customer.merged_by_migration", "customer", keep_id,
               {"source_customer_id": source_id, "tickets_moved": tickets, "messages_moved": messages,
                "reason": partition.split(",")[-1].strip()})
    return len(pairs)


def upgrade() -> None:
    bind = op.get_bind()

    # 1. Columns
    op.add_column("customers", sa.Column("environment", sa.String(16), nullable=False, server_default="production"))
    op.add_column("customers", sa.Column("status", sa.String(16), nullable=False, server_default="active"))
    op.add_column("customers", sa.Column("merged_into_id", sa.String(), nullable=True))
    op.add_column("customers", sa.Column("archived_at", sa.DateTime(), nullable=True))
    op.add_column("customers", sa.Column("erased_at", sa.DateTime(), nullable=True))
    op.create_foreign_key("fk_customers_merged_into_id", "customers", "customers", ["merged_into_id"], ["id"])

    # The old (organization_id, email) constraint goes first: lowercasing can make
    # two rows equal, and those are resolved by merging (step 3), not by failing.
    op.drop_constraint("uq_customers_organization_email", "customers", type_="unique")

    # 2. Normalise
    op.execute("UPDATE customers SET email = lower(btrim(email)) WHERE email <> lower(btrim(email))")
    op.execute("UPDATE customers SET external_id = NULLIF(btrim(external_id), '') WHERE external_id IS NOT NULL")
    op.execute("UPDATE customers SET company = NULLIF(btrim(company), '') WHERE company IS NOT NULL")
    op.execute(r"""
        UPDATE customers SET name = btrim(regexp_replace(name, '\s*<[^<>]*@[^<>]*>\s*$', ''), ' "')
        WHERE name ~ '<[^<>]*@[^<>]*>\s*$'
    """)
    op.execute("""
        UPDATE customers SET name = split_part(email, '@', 1)
        WHERE btrim(coalesce(name, '')) = '' OR lower(btrim(name)) = email
    """)

    # 3. Collisions
    email_merges = _merge_duplicates(bind, "organization_id, environment, email", "status <> 'merged'")
    external_merges = _merge_duplicates(
        bind, "organization_id, environment, external_id",
        "external_id IS NOT NULL AND status IN ('active', 'archived')",
    )
    log.info("customers: merged %d duplicate emails and %d duplicate external ids", email_merges, external_merges)

    # 4-6. Indexes and constraints
    op.create_index("uq_customers_org_env_email", "customers", ["organization_id", "environment", "email"],
                    unique=True, postgresql_where=sa.text(LIVE_EMAIL))
    op.create_index("uq_customers_org_env_external_id", "customers",
                    ["organization_id", "environment", "external_id"],
                    unique=True, postgresql_where=sa.text(LIVE_EXTERNAL_ID))
    op.create_index("ix_customers_org_status", "customers", ["organization_id", "status"])
    op.create_check_constraint("ck_customers_status", "customers",
                               "status IN ('active', 'archived', 'merged', 'erased')")
    op.create_check_constraint("ck_customers_environment", "customers", "environment IN ('test', 'production')")
    op.create_check_constraint(
        "ck_customers_merged_into", "customers",
        "(status = 'merged' AND merged_into_id IS NOT NULL) OR (status <> 'merged' AND merged_into_id IS NULL)",
    )

    # 7. API keys: strip the formerly reserved customers:* scopes.
    stripped = 0
    for key_id, org_id, scopes in bind.execute(sa.text("SELECT id, organization_id, scopes FROM api_keys")).all():
        current = scopes if isinstance(scopes, list) else json.loads(scopes or "[]")
        removed = [s for s in current if s in STRIPPED_SCOPES]
        if not removed:
            continue
        kept = [s for s in current if s not in STRIPPED_SCOPES]
        bind.execute(sa.text("UPDATE api_keys SET scopes = CAST(:s AS JSON) WHERE id = :id"),
                     {"s": json.dumps(kept), "id": key_id})
        _audit(bind, org_id, "api_key.scopes_stripped", "api_key", key_id,
               {"removed": removed, "reason": "doc15_customer_scopes_now_grantable"})
        stripped += 1
    log.info("api_keys: removed customers:* scopes from %d keys", stripped)


def downgrade() -> None:
    bind = op.get_bind()
    erased = bind.execute(sa.text("SELECT count(*) FROM customers WHERE status = 'erased'")).scalar_one()
    if erased:
        raise RuntimeError(
            f"Refusing to downgrade: {erased} erased customer(s) exist; the old schema cannot represent erasure."
        )
    dupes = bind.execute(sa.text(
        "SELECT count(*) FROM (SELECT 1 FROM customers GROUP BY organization_id, email HAVING count(*) > 1) d"
    )).scalar_one()
    if dupes:
        raise RuntimeError(
            f"Refusing to downgrade: {dupes} email(s) are used by more than one customer in an organization "
            "(test/production pairs or merged records); uq_customers_organization_email would fail."
        )

    op.drop_constraint("ck_customers_merged_into", "customers", type_="check")
    op.drop_constraint("ck_customers_environment", "customers", type_="check")
    op.drop_constraint("ck_customers_status", "customers", type_="check")
    op.drop_index("ix_customers_org_status", table_name="customers")
    op.drop_index("uq_customers_org_env_external_id", table_name="customers")
    op.drop_index("uq_customers_org_env_email", table_name="customers")
    op.create_unique_constraint("uq_customers_organization_email", "customers", ["organization_id", "email"])
    op.drop_constraint("fk_customers_merged_into_id", "customers", type_="foreignkey")
    op.drop_column("customers", "erased_at")
    op.drop_column("customers", "archived_at")
    op.drop_column("customers", "merged_into_id")
    op.drop_column("customers", "status")
    op.drop_column("customers", "environment")
