"""Stripe billing (doc 19). Active only when ``settings.BILLING_MODE == "stripe"``.

Webhook processing, in one transaction per event:

1. Verify the signature (``stripe.Webhook.construct_event``) → 400 ``invalid_signature``.
2. Insert the ``stripe_events`` row (unique ``event_id``). A redelivery → 200 ``duplicate``,
   nothing applied; two parallel deliveries serialise on the unique key.
3. Resolve the organization: ``metadata.organization_id`` → ``stripe_customer_id`` →
   ``client_reference_id`` (checkout only), then lock it (``lock_organization``).
4. ``billing_source = manual`` → ``ignored_manual`` (a completed checkout is the exception: it
   moves the organization to ``stripe``). Subscription events older than
   ``organizations.billing_state_at`` → ``stale``. Otherwise apply; when ``STRIPE_SECRET_KEY``
   is set the subscription is fetched from Stripe and THAT state is applied (falls back to the
   event's object when the fetch fails).
5. Permanent problems (unknown organization or price, missing metadata, customer already linked
   to another organization) → the event is recorded ``failed`` with an ``error_code`` and the
   answer is 200, so Stripe doesn't retry forever; the platform lists failed events. Anything
   else (database errors) → rollback and 500, so Stripe retries.

Plan changes always go through ``billing_service.change_plan`` (source ``stripe``/``system``).
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import billing_policy as bp
from app.core.billing_policy import BillingRuleError, StripeEventError
from app.core.config import settings
from app.models.audit import AuditLogORM
from app.models.billing import StripeEventORM
from app.models.org import OrganizationORM
from app.services import billing_service

try:  # Manual mode works without the package; stripe mode refuses to start without it.
    import stripe
except ImportError:  # pragma: no cover - exercised only when the dependency is missing
    stripe = None

logger = logging.getLogger("app.stripe")


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _ts(value) -> datetime | None:
    if value in (None, ""):
        return None
    try:
        return datetime.fromtimestamp(int(value), UTC).replace(tzinfo=None)
    except (TypeError, ValueError, OverflowError):
        return None


def stripe_enabled() -> bool:
    return getattr(settings, "BILLING_MODE", "manual") == "stripe"


def price_map() -> dict[str, str]:
    """{price_id: plan}; validated at startup in stripe mode (legacy/unknown plans refused)."""
    try:
        return bp.parse_price_map(getattr(settings, "STRIPE_PRICE_TO_PLAN", ""))
    except ValueError:
        logger.error("STRIPE_PRICE_TO_PLAN is invalid; no price is mapped")
        return {}


def price_for_plan(plan: str) -> str | None:
    for price_id, mapped in price_map().items():
        if mapped == plan:
            return price_id
    return None


def _to_dict(obj) -> dict:
    if obj is None:
        return {}
    if isinstance(obj, dict):
        return obj
    for attr in ("to_dict_recursive", "to_dict"):
        fn = getattr(obj, attr, None)
        if callable(fn):
            return fn()
    return dict(obj)


def _id(value) -> str | None:
    if isinstance(value, dict):
        return value.get("id")
    return value or None


# ── Stripe API calls (the only place the SDK is called; tests monkeypatch the SDK) ──────────


def construct_event(payload: bytes, sig_header: str | None) -> dict:
    if stripe is None or not settings.STRIPE_WEBHOOK_SECRET or not sig_header:
        raise BillingRuleError("invalid_signature", 400)
    try:
        stripe.Webhook.construct_event(payload, sig_header, settings.STRIPE_WEBHOOK_SECRET)
        return json.loads(payload)
    except Exception as exc:  # SignatureVerificationError, ValueError (bad JSON)
        logger.warning("stripe webhook: signature or payload rejected (%s)", type(exc).__name__)
        raise BillingRuleError("invalid_signature", 400) from exc


def fetch_subscription(subscription_id: str | None) -> dict | None:
    """The subscription as Stripe has it now, or None (no key, no id, or Stripe failed)."""
    if not subscription_id or stripe is None or not settings.STRIPE_SECRET_KEY:
        return None
    try:
        return _to_dict(stripe.Subscription.retrieve(subscription_id, api_key=settings.STRIPE_SECRET_KEY))
    except Exception as exc:
        logger.warning("stripe: could not fetch subscription %s (%s)", subscription_id, type(exc).__name__)
        return None


def create_checkout_session(org: OrganizationORM, plan: str) -> str:
    price_id = price_for_plan(plan)
    if not price_id:
        raise BillingRuleError("plan_not_available", 422)
    base = settings.FRONTEND_URL.rstrip("/")
    params = {
        "mode": "subscription",
        "line_items": [{"price": price_id, "quantity": 1}],
        "client_reference_id": org.id,
        "metadata": {"organization_id": org.id},
        "subscription_data": {"metadata": {"organization_id": org.id}},
        "success_url": f"{base}/settings?billing=success#section-billing",
        "cancel_url": f"{base}/settings?billing=canceled#section-billing",
    }
    if org.stripe_customer_id:
        params["customer"] = org.stripe_customer_id
    try:
        session = stripe.checkout.Session.create(api_key=settings.STRIPE_SECRET_KEY, **params)
    except Exception as exc:
        logger.warning("stripe: checkout session failed org=%s (%s)", org.id, type(exc).__name__)
        raise BillingRuleError("stripe_unavailable", 502) from exc
    return _to_dict(session).get("url")


def create_portal_session(org: OrganizationORM) -> str:
    if not org.stripe_customer_id:
        raise BillingRuleError("billing_not_linked", 409)
    try:
        session = stripe.billing_portal.Session.create(
            api_key=settings.STRIPE_SECRET_KEY, customer=org.stripe_customer_id,
            return_url=f"{settings.FRONTEND_URL.rstrip('/')}/settings#section-billing",
        )
    except Exception as exc:
        logger.warning("stripe: portal session failed org=%s (%s)", org.id, type(exc).__name__)
        raise BillingRuleError("stripe_unavailable", 502) from exc
    return _to_dict(session).get("url")


# ── Mapping ──────────────────────────────────────────────────────────────────


def plan_for_subscription(sub: dict, *, organization_id: str | None = None) -> str:
    """Read ALL items; the highest-ranked mapped plan wins; unknown prices are ignored."""
    prices = price_map()
    best: str | None = None
    for item in ((sub.get("items") or {}).get("data") or []):
        price_id = _id((item or {}).get("price"))
        plan = prices.get(price_id) if price_id else None
        if plan is None:
            logger.warning("stripe: subscription %s has unmapped price %s (ignored)", sub.get("id"), price_id)
            continue
        if best is None or bp.PLAN_RANK.get(plan, 0) > bp.PLAN_RANK.get(best, 0):
            best = plan
    if best is None:
        raise StripeEventError("unknown_price", organization_id=organization_id)
    return best


def _period_end(sub: dict) -> datetime | None:
    if sub.get("current_period_end"):
        return _ts(sub["current_period_end"])
    ends = [i.get("current_period_end") for i in ((sub.get("items") or {}).get("data") or []) if i]
    ends = [e for e in ends if e]
    return _ts(max(ends)) if ends else None


def _invoice_subscription(obj: dict) -> tuple[str | None, dict]:
    """(subscription id, subscription metadata) of an invoice, across Stripe API versions."""
    details = (obj.get("parent") or {}).get("subscription_details") or obj.get("subscription_details") or {}
    sub_id = _id(obj.get("subscription")) or _id(details.get("subscription"))
    return sub_id, details.get("metadata") or {}


async def resolve_organization(db: AsyncSession, event_type: str, obj: dict) -> OrganizationORM:
    metadata = dict(obj.get("metadata") or {})
    if event_type.startswith("invoice."):
        metadata = {**_invoice_subscription(obj)[1], **metadata}
    candidates = []
    if metadata.get("organization_id"):
        candidates.append(("id", metadata["organization_id"]))
    customer = _id(obj.get("customer"))
    if customer:
        candidates.append(("customer", customer))
    if event_type == "checkout.session.completed" and obj.get("client_reference_id"):
        candidates.append(("id", obj["client_reference_id"]))
    if not candidates:
        raise StripeEventError("missing_metadata")
    for kind, value in candidates:
        column = OrganizationORM.id if kind == "id" else OrganizationORM.stripe_customer_id
        org_id = (await db.execute(select(OrganizationORM.id).where(column == value))).scalar_one_or_none()
        if org_id:
            from app.services.organization_service import lock_organization

            await lock_organization(db, org_id)
            return (await db.execute(
                select(OrganizationORM).where(OrganizationORM.id == org_id).execution_options(populate_existing=True)
            )).scalar_one()
    raise StripeEventError("unknown_organization")


async def _check_customer(db: AsyncSession, org: OrganizationORM, customer_id: str | None) -> None:
    if not customer_id or org.stripe_customer_id == customer_id:
        return
    other = (await db.execute(
        select(OrganizationORM.id).where(OrganizationORM.stripe_customer_id == customer_id,
                                         OrganizationORM.id != org.id)
    )).scalar_one_or_none()
    if other:
        raise StripeEventError("customer_conflict", organization_id=org.id)


def _audit(db: AsyncSession, org: OrganizationORM, action: str, actor_type: str, metadata: dict) -> None:
    db.add(AuditLogORM(organization_id=org.id, actor_type=actor_type, actor_user_id=None, action=action,
                       resource_type="organization", resource_id=org.id, metadata_json=metadata))


def _jsonable(values: dict) -> dict:
    return {k: (v.isoformat() if isinstance(v, datetime) else v) for k, v in values.items()}


async def _start_grace(db: AsyncSession, org: OrganizationORM, since: datetime) -> None:
    if org.grace_until is not None:
        return
    org.grace_until = since + bp.GRACE
    await billing_service.notify_organization(
        db, org.id, "billing.past_due", "Payment failed",
        f"We couldn't collect the payment for your RelayAI subscription. Your {org.plan} plan stays "
        f"active until {org.grace_until:%Y-%m-%d} (UTC); after that the organization moves to Starter. "
        "Update the payment method under Settings → Billing → Manage billing.",
        owner_only=True,
    )


async def _clear_grace(db: AsyncSession, org: OrganizationORM) -> None:
    if org.grace_until is None:
        return
    org.grace_until = None
    await billing_service.notify_organization(
        db, org.id, "billing.recovered", "Payment received",
        "Thanks — the payment went through and your subscription is active again.", owner_only=True,
    )


async def apply_subscription(
    db: AsyncSession, org: OrganizationORM, sub: dict, *, at: datetime, actor: str,
    actor_type: str = "stripe", deleted: bool = False,
) -> dict:
    """Map one subscription state onto the organization (doc 19 status table). Validation first,
    so a StripeEventError never leaves a half-applied change."""
    status = sub.get("status") or ("canceled" if deleted else None)
    if status not in bp.SUBSCRIPTION_STATUSES:
        raise StripeEventError("unknown_status", organization_id=org.id)
    access = bp.STATUS_ACCESS[status]
    plan = plan_for_subscription(sub, organization_id=org.id) if access == bp.ACCESS_PLAN else None
    customer = _id(sub.get("customer"))
    await _check_customer(db, org, customer)

    before = {"plan": org.plan, "subscription_status": org.subscription_status, "grace_until": org.grace_until}
    if customer:
        org.stripe_customer_id = customer
    org.stripe_subscription_id = sub.get("id") or org.stripe_subscription_id
    org.subscription_status = status
    org.current_period_end = _period_end(sub)
    org.trial_end = _ts(sub.get("trial_end"))
    org.billing_state_at = at if org.billing_state_at is None else max(org.billing_state_at, at)
    source = "system" if actor_type == "system" else "stripe"
    if access == bp.ACCESS_PLAN:
        if org.plan != plan:
            await billing_service.change_plan(db, org, plan, source=source, actor=actor,
                                              reason=f"subscription {status}")
        await _clear_grace(db, org)
    elif access == bp.ACCESS_GRACE:
        await _start_grace(db, org, at)
    elif access == bp.ACCESS_DOWNGRADE:
        org.grace_until = None
        if org.plan != bp.FALLBACK_PLAN:
            await billing_service.change_plan(db, org, bp.FALLBACK_PLAN, source=source, actor=actor,
                                              reason=f"subscription {status}")
            await billing_service.notify_organization(
                db, org.id, "billing.downgraded", "Subscription ended",
                f"Your subscription is {status.replace('_', ' ')}, so the organization moved to the Starter "
                "plan. Nothing was deleted; usage above Starter's limits is blocked until you subscribe again.",
                owner_only=True,
            )
    after = {"plan": org.plan, "subscription_status": status, "grace_until": org.grace_until}
    if before != after:
        _audit(db, org, "organization.subscription_updated", actor_type,
               {"actor": actor, "before": _jsonable(before), "after": _jsonable(after)})
    await db.flush()
    return {"status": status, "access": access, "plan": org.plan}


# ── Event processing ─────────────────────────────────────────────────────────


async def process_event(db: AsyncSession, event: dict, created: datetime) -> tuple[str, str | None]:
    """Apply one verified event. Returns (status, organization_id). Raises StripeEventError."""
    event_type = event.get("type") or ""
    obj = ((event.get("data") or {}).get("object")) or {}
    if event_type not in bp.HANDLED_EVENTS:
        return bp.EV_IGNORED_UNHANDLED, None
    org = await resolve_organization(db, event_type, obj)
    actor = event.get("id") or "stripe"

    if event_type == "checkout.session.completed":
        customer = _id(obj.get("customer"))
        await _check_customer(db, org, customer)
        before = {"billing_source": org.billing_source, "stripe_customer_linked": bool(org.stripe_customer_id)}
        if customer:
            org.stripe_customer_id = customer
        org.stripe_subscription_id = _id(obj.get("subscription")) or org.stripe_subscription_id
        org.billing_source = "stripe"
        _audit(db, org, "organization.billing_linked", "stripe",
               {"actor": actor, "before": before, "after": {"billing_source": "stripe"}})
        sub = fetch_subscription(org.stripe_subscription_id)
        if sub:
            await apply_subscription(db, org, sub, at=created, actor=actor)
        await db.flush()
        return bp.EV_PROCESSED, org.id

    if org.billing_source != "stripe":
        return bp.EV_IGNORED_MANUAL, org.id

    if event_type in bp.SUBSCRIPTION_EVENTS:
        if org.billing_state_at is not None and created < org.billing_state_at:
            return bp.EV_STALE, org.id
        sub = fetch_subscription(obj.get("id")) or obj
        await apply_subscription(db, org, sub, at=created, actor=actor,
                                 deleted=event_type == "customer.subscription.deleted")
        return bp.EV_PROCESSED, org.id

    # invoice.payment_failed / invoice.paid
    sub_id, _meta = _invoice_subscription(obj)
    sub = fetch_subscription(sub_id)
    if sub and (org.billing_state_at is None or created >= org.billing_state_at):
        await apply_subscription(db, org, sub, at=created, actor=actor)
    elif event_type == "invoice.payment_failed":
        if org.subscription_status == "past_due":
            await _start_grace(db, org, created)
    else:  # invoice.paid
        if org.subscription_status == "past_due":
            org.subscription_status = "active"
        await _clear_grace(db, org)
    await db.flush()
    return bp.EV_PROCESSED, org.id


async def _insert_event(db: AsyncSession, event: dict, created: datetime | None, *, status: str = "received",
                        organization_id: str | None = None, error_code: str | None = None) -> bool:
    from app.models.base import make_id
    from app.services.usage_service import _dialect_insert

    insert = _dialect_insert(db)
    now = _now()
    result = await db.execute(
        insert(StripeEventORM.__table__)
        .values(id=make_id("SEV"), event_id=event["id"], type=(event.get("type") or "")[:128],
                stripe_created_at=created, organization_id=organization_id, received_at=now,
                processed_at=now if status != "received" else None, status=status, error_code=error_code,
                payload=event)
        .on_conflict_do_nothing(index_elements=["event_id"])
        .returning(StripeEventORM.__table__.c.id)
    )
    return result.scalar_one_or_none() is not None


async def handle_webhook(db: AsyncSession, payload: bytes, sig_header: str | None) -> dict:
    event = construct_event(payload, sig_header)
    event_id = event.get("id")
    if not event_id or not event.get("type"):
        raise BillingRuleError("invalid_signature", 400, "The event has no id or type.")
    created = _ts(event.get("created")) or _now()
    try:
        if not await _insert_event(db, event, created):
            await db.rollback()
            return {"received": True, "event_id": event_id, "status": bp.EV_DUPLICATE}
        status, org_id = await process_event(db, event, created)
        await db.execute(
            update(StripeEventORM).where(StripeEventORM.event_id == event_id)
            .values(status=status, organization_id=org_id, processed_at=_now())
            .execution_options(synchronize_session=False)
        )
        await db.commit()
        if status == bp.EV_PROCESSED:
            logger.info("stripe: event %s %s applied org=%s", event_id, event.get("type"), org_id)
        return {"received": True, "event_id": event_id, "status": status}
    except StripeEventError as exc:
        await db.rollback()
        logger.error("stripe: event %s %s failed permanently: %s", event_id, event.get("type"), exc.code)
        try:
            await _insert_event(db, event, created, status=bp.EV_FAILED,
                                organization_id=exc.organization_id, error_code=exc.code)
            await db.commit()
        except Exception as inner:
            await db.rollback()
            logger.exception("stripe: could not record failed event %s", event_id)
            raise BillingRuleError("temporary_failure", 500, "Temporary failure; Stripe will retry.") from inner
        return {"received": True, "event_id": event_id, "status": bp.EV_FAILED, "error_code": exc.code}
    except BillingRuleError:
        await db.rollback()
        raise
    except Exception as exc:
        await db.rollback()
        logger.exception("stripe: event %s %s hit a temporary error; Stripe will retry", event_id, event.get("type"))
        raise BillingRuleError("temporary_failure", 500, "Temporary failure; Stripe will retry.") from exc


# ── Platform reconciliation, grace expiry, retention ──────────────────────────


async def sync_organization(db: AsyncSession, org: OrganizationORM, *, actor: str,
                            actor_type: str = "stripe") -> dict:
    """Fetch the organization's subscription from Stripe and apply it (fetched state is the truth).
    Caller audits and commits."""
    if not stripe_enabled():
        raise BillingRuleError("billing_not_enabled", 501)
    if org.billing_source != "stripe" or not org.stripe_subscription_id:
        raise BillingRuleError("billing_not_linked", 409)
    sub = fetch_subscription(org.stripe_subscription_id)
    if sub is None:
        raise BillingRuleError("stripe_unavailable", 502)
    before = {"plan": org.plan, "subscription_status": org.subscription_status}
    try:
        await apply_subscription(db, org, sub, at=_now(), actor=actor, actor_type=actor_type)
    except StripeEventError as exc:
        await db.rollback()
        raise BillingRuleError(exc.code, 409, f"Stripe state can't be applied: {exc.code}.") from exc
    after = {"plan": org.plan, "subscription_status": org.subscription_status}
    return {"before": before, "after": after, "changed": before != after}


async def reconcile_with_stripe(db: AsyncSession) -> dict:
    """Daily: compare every stripe-billed organization with Stripe and apply mismatches."""
    out = {"checked": 0, "mismatches": 0, "failed": 0}
    if not stripe_enabled() or not settings.STRIPE_SECRET_KEY:
        return out
    org_ids = (await db.execute(
        select(OrganizationORM.id).where(OrganizationORM.billing_source == "stripe",
                                         OrganizationORM.stripe_subscription_id.is_not(None))
    )).scalars().all()
    from app.services.organization_service import lock_organization

    for org_id in org_ids:
        out["checked"] += 1
        try:
            await lock_organization(db, org_id)
            org = (await db.execute(select(OrganizationORM).where(OrganizationORM.id == org_id)
                                    .execution_options(populate_existing=True))).scalar_one()
            result = await sync_organization(db, org, actor="reconciliation", actor_type="system")
            if result["changed"]:
                out["mismatches"] += 1
                logger.warning("stripe reconciliation: org=%s before=%s after=%s", org_id,
                               result["before"], result["after"])
            await db.commit()
        except Exception:
            await db.rollback()
            out["failed"] += 1
            logger.exception("stripe reconciliation failed org=%s", org_id)
    return out


async def expire_grace_periods(db: AsyncSession, now: datetime | None = None) -> int:
    """Past-due organizations whose grace ended move to starter (source system), owner notified."""
    from app.services.organization_service import lock_organization

    now = now or _now()
    org_ids = (await db.execute(
        select(OrganizationORM.id).where(
            OrganizationORM.billing_source == "stripe",
            OrganizationORM.subscription_status == "past_due",
            OrganizationORM.grace_until.is_not(None),
            OrganizationORM.grace_until < now,
        )
    )).scalars().all()
    moved = 0
    for org_id in org_ids:
        try:
            await lock_organization(db, org_id)
            org = (await db.execute(select(OrganizationORM).where(OrganizationORM.id == org_id)
                                    .execution_options(populate_existing=True))).scalar_one()
            if org.subscription_status != "past_due" or org.grace_until is None or org.grace_until >= now:
                await db.rollback()
                continue
            org.grace_until = None
            if org.plan != bp.FALLBACK_PLAN:
                await billing_service.change_plan(db, org, bp.FALLBACK_PLAN, source="system",
                                                  actor="grace_expiry", reason="grace period ended")
            await billing_service.notify_organization(
                db, org.id, "billing.grace_expired", "Grace period ended",
                "The payment for your subscription is still missing, so the organization moved to the "
                "Starter plan. Nothing was deleted. Update the payment method under Settings → Billing "
                "to restore your plan.", owner_only=True,
            )
            await db.commit()
            moved += 1
        except Exception:
            await db.rollback()
            logger.exception("billing: grace expiry failed org=%s", org_id)
    return moved


async def purge_old_events(db: AsyncSession, now: datetime | None = None) -> int:
    cutoff = (now or _now()) - timedelta(days=bp.STRIPE_EVENT_RETENTION_DAYS)
    result = await db.execute(delete(StripeEventORM).where(StripeEventORM.received_at < cutoff))
    await db.commit()
    return result.rowcount or 0
