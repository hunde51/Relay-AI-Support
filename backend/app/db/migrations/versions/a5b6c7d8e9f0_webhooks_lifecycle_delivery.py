"""Webhooks: lifecycle, encrypted secrets, durable delivery, attempt history

Revision ID: a5b6c7d8e9f0
Revises: f4a5b6c7d8e9
Create Date: 2026-12-15 14:00:00.000000

Doc 17. No row is deleted (retention handles history afterwards).

webhook_endpoints
  - status from is_active (true → active, false → paused); environment = all for every
    existing endpoint (keeps today's behaviour: every event goes to every endpoint);
    description, rotation, failure and lifecycle columns.
  - Events cleaned against the catalog: unknown names and duplicates removed; an endpoint left
    with no events is paused. Counts logged.
  - Secrets encrypted with app.core.encrypt (webhook HKDF label) into secret_encrypted; the
    plaintext column is dropped only after every row is copied. Run the migration with the
    same EMAIL_ENCRYPTION_KEY / JWT_SECRET as the application.
  - last_delivery_at / last_success_at backfilled from the delivery history.
  - CHECKs: status, environment, is_active = (status = 'active'), consecutive_failures ≥ 0.
webhook_deliveries
  - event_id = legacy:<id>, max_attempts 8, next_attempt_at, error_code, completed_at.
  - Statuses: delivered/failed stay (completed_at = last attempt or creation); pending stays and
    becomes due now, except pending rows older than 72 hours, which are canceled
    (error_code legacy_expired) so an upgrade never fires stale events; any other value →
    failed (error_code legacy_status). Counts logged.
  - CHECKs (status, attempts); indexes (endpoint_id, created_at), (status, next_attempt_at).
webhook_delivery_attempts
  - new table (no backfill: the old schema kept no per-attempt detail).

Downgrade: drops the attempts table and the new columns, decrypts secrets back into the
plaintext column (deleted endpoints, whose secret was cleared, get an unusable random secret),
maps delivering/retrying → pending and canceled → failed.
"""
import logging
import secrets as pysecrets
from datetime import datetime, timedelta, timezone

import sqlalchemy as sa
from alembic import op

revision = "a5b6c7d8e9f0"
down_revision = "f4a5b6c7d8e9"
branch_labels = None
depends_on = None

log = logging.getLogger("alembic.runtime.migration")

CATALOG = (
    "ticket.created", "ticket.updated", "ticket.resolved", "ticket.closed",
    "ticket.reopened", "ticket.assigned", "ticket.escalated",
)

endpoints = sa.table(
    "webhook_endpoints",
    sa.column("id", sa.String), sa.column("events", sa.JSON), sa.column("status", sa.String),
    sa.column("is_active", sa.Boolean), sa.column("secret", sa.String), sa.column("secret_encrypted", sa.Text),
)


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def upgrade() -> None:
    from app.core.encrypt import encrypt_webhook_secret

    bind = op.get_bind()

    # ── webhook_endpoints ────────────────────────────────────────────────────
    with op.batch_alter_table("webhook_endpoints") as b:
        b.add_column(sa.Column("status", sa.String(16), nullable=False, server_default="active"))
        b.add_column(sa.Column("environment", sa.String(16), nullable=False, server_default="production"))
        b.add_column(sa.Column("description", sa.String(200)))
        b.add_column(sa.Column("secret_encrypted", sa.Text))
        b.add_column(sa.Column("previous_secret_encrypted", sa.Text))
        b.add_column(sa.Column("previous_secret_expires_at", sa.DateTime))
        b.add_column(sa.Column("secret_rotated_at", sa.DateTime))
        b.add_column(sa.Column("consecutive_failures", sa.Integer, nullable=False, server_default="0"))
        b.add_column(sa.Column("failing_since", sa.DateTime))
        b.add_column(sa.Column("last_success_at", sa.DateTime))
        b.add_column(sa.Column("last_delivery_at", sa.DateTime))
        b.add_column(sa.Column("disabled_at", sa.DateTime))
        b.add_column(sa.Column("deleted_at", sa.DateTime))

    bind.execute(sa.text(
        "UPDATE webhook_endpoints SET status = CASE WHEN is_active THEN 'active' ELSE 'paused' END, "
        "environment = 'all'"
    ))

    names_removed = endpoints_cleaned = endpoints_paused = encrypted = 0
    for ep_id, events, secret in bind.execute(sa.select(endpoints.c.id, endpoints.c.events, endpoints.c.secret)).all():
        values: dict = {"secret_encrypted": encrypt_webhook_secret(secret)}
        encrypted += 1
        original = list(events or []) if isinstance(events, list) else []
        cleaned: list[str] = []
        for name in original:
            if isinstance(name, str) and name in CATALOG and name not in cleaned:
                cleaned.append(name)
        if cleaned != original or not isinstance(events, list):
            names_removed += len(original) - len(cleaned)
            endpoints_cleaned += 1
            values["events"] = cleaned
        if not cleaned:
            values.update(status="paused", is_active=False)
            endpoints_paused += 1
        bind.execute(endpoints.update().where(endpoints.c.id == ep_id).values(**values))
    log.info("webhook_endpoints: %d secrets encrypted", encrypted)
    log.info("webhook_endpoints: %d unknown/duplicate event names removed from %d endpoints; "
             "%d endpoints left without events paused", names_removed, endpoints_cleaned, endpoints_paused)

    missing = bind.execute(sa.text(
        "SELECT count(*) FROM webhook_endpoints WHERE secret_encrypted IS NULL")).scalar_one()
    if missing:
        raise RuntimeError(f"{missing} webhook secrets were not encrypted; plaintext column kept")
    with op.batch_alter_table("webhook_endpoints") as b:
        b.drop_column("secret")

    bind.execute(sa.text(
        "UPDATE webhook_endpoints e SET "
        "last_delivery_at = (SELECT max(d.last_attempt_at) FROM webhook_deliveries d WHERE d.endpoint_id = e.id), "
        "last_success_at = (SELECT max(d.last_attempt_at) FROM webhook_deliveries d "
        "                   WHERE d.endpoint_id = e.id AND d.status = 'delivered')"
    ))

    op.create_check_constraint(
        "ck_webhook_endpoints_status", "webhook_endpoints", "status IN ('active','paused','disabled','deleted')")
    op.create_check_constraint(
        "ck_webhook_endpoints_environment", "webhook_endpoints", "environment IN ('production','test','all')")
    op.create_check_constraint(
        "ck_webhook_endpoints_is_active", "webhook_endpoints",
        "(status = 'active' AND is_active) OR (status <> 'active' AND NOT is_active)")
    op.create_check_constraint("ck_webhook_endpoints_failures", "webhook_endpoints", "consecutive_failures >= 0")

    # ── webhook_deliveries ───────────────────────────────────────────────────
    with op.batch_alter_table("webhook_deliveries") as b:
        b.add_column(sa.Column("event_id", sa.String(64)))
        b.add_column(sa.Column("max_attempts", sa.Integer, nullable=False, server_default="8"))
        b.add_column(sa.Column("next_attempt_at", sa.DateTime))
        b.add_column(sa.Column("error_code", sa.String(64)))
        b.add_column(sa.Column("completed_at", sa.DateTime))

    now = _now()
    bind.execute(sa.text("UPDATE webhook_deliveries SET event_id = 'legacy:' || id"))
    unknown = bind.execute(sa.text(
        "UPDATE webhook_deliveries SET status = 'failed', error_code = 'legacy_status' "
        "WHERE status NOT IN ('pending','delivered','failed')")).rowcount
    expired = bind.execute(sa.text(
        "UPDATE webhook_deliveries SET status = 'canceled', error_code = 'legacy_expired', completed_at = :now "
        "WHERE status = 'pending' AND created_at < :cutoff"), {"now": now, "cutoff": now - timedelta(hours=72)}).rowcount
    due = bind.execute(sa.text(
        "UPDATE webhook_deliveries SET next_attempt_at = :now WHERE status = 'pending'"), {"now": now}).rowcount
    bind.execute(sa.text(
        "UPDATE webhook_deliveries SET completed_at = coalesce(last_attempt_at, created_at) "
        "WHERE status IN ('delivered','failed') AND completed_at IS NULL"))
    log.info("webhook_deliveries: %d pending kept (due now), %d pending older than 72 h canceled "
             "(legacy_expired), %d unknown statuses → failed (legacy_status)", due, expired, unknown)

    with op.batch_alter_table("webhook_deliveries") as b:
        b.alter_column("event_id", existing_type=sa.String(64), nullable=False)
    op.create_check_constraint(
        "ck_webhook_deliveries_status", "webhook_deliveries",
        "status IN ('pending','delivering','retrying','delivered','failed','canceled')")
    op.create_check_constraint(
        "ck_webhook_deliveries_attempts", "webhook_deliveries", "attempts >= 0 AND max_attempts >= 1")
    op.create_index("ix_webhook_deliveries_endpoint_created", "webhook_deliveries", ["endpoint_id", "created_at"])
    op.create_index("ix_webhook_deliveries_status_next", "webhook_deliveries", ["status", "next_attempt_at"])

    # ── webhook_delivery_attempts ────────────────────────────────────────────
    op.create_table(
        "webhook_delivery_attempts",
        sa.Column("id", sa.String, primary_key=True),
        sa.Column("delivery_id", sa.String, sa.ForeignKey("webhook_deliveries.id"), nullable=False),
        sa.Column("attempt", sa.Integer, nullable=False),
        sa.Column("started_at", sa.DateTime, nullable=False),
        sa.Column("duration_ms", sa.Integer),
        sa.Column("response_status", sa.Integer),
        sa.Column("error_code", sa.String(64)),
        sa.Column("response_excerpt", sa.Text),
        sa.UniqueConstraint("delivery_id", "attempt", name="uq_webhook_delivery_attempts_delivery_attempt"),
    )


def downgrade() -> None:
    from app.core.encrypt import decrypt_webhook_secret

    bind = op.get_bind()
    op.drop_table("webhook_delivery_attempts")

    op.drop_index("ix_webhook_deliveries_status_next", table_name="webhook_deliveries")
    op.drop_index("ix_webhook_deliveries_endpoint_created", table_name="webhook_deliveries")
    op.drop_constraint("ck_webhook_deliveries_attempts", "webhook_deliveries", type_="check")
    op.drop_constraint("ck_webhook_deliveries_status", "webhook_deliveries", type_="check")
    bind.execute(sa.text("UPDATE webhook_deliveries SET status = 'pending' WHERE status IN ('delivering','retrying')"))
    bind.execute(sa.text("UPDATE webhook_deliveries SET status = 'failed' WHERE status = 'canceled'"))
    with op.batch_alter_table("webhook_deliveries") as b:
        for col in ("completed_at", "error_code", "next_attempt_at", "max_attempts", "event_id"):
            b.drop_column(col)

    for name in ("ck_webhook_endpoints_failures", "ck_webhook_endpoints_is_active",
                 "ck_webhook_endpoints_environment", "ck_webhook_endpoints_status"):
        op.drop_constraint(name, "webhook_endpoints", type_="check")
    with op.batch_alter_table("webhook_endpoints") as b:
        b.add_column(sa.Column("secret", sa.String))
    restored = placeholder = 0
    for ep_id, cipher in bind.execute(sa.select(endpoints.c.id, endpoints.c.secret_encrypted)).all():
        if cipher:
            plain = decrypt_webhook_secret(cipher)
            restored += 1
        else:
            plain = pysecrets.token_hex(32)  # deleted endpoint: secret was cleared
            placeholder += 1
        bind.execute(endpoints.update().where(endpoints.c.id == ep_id).values(secret=plain))
    log.info("webhook_endpoints: %d secrets decrypted back, %d deleted endpoints given an unusable secret",
             restored, placeholder)
    with op.batch_alter_table("webhook_endpoints") as b:
        b.alter_column("secret", existing_type=sa.String, nullable=False)
        for col in ("deleted_at", "disabled_at", "last_delivery_at", "last_success_at", "failing_since",
                    "consecutive_failures", "secret_rotated_at", "previous_secret_expires_at",
                    "previous_secret_encrypted", "secret_encrypted", "description", "environment", "status"):
            b.drop_column(col)
