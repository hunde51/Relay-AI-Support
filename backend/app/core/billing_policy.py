"""Billing, plan-change and over-limit rules (doc 19).

Billing mode (``settings.BILLING_MODE``)
    ``manual`` (default): plans are access tiers the platform admin assigns; the Stripe webhook
    answers 501 ``billing_not_enabled`` and there is no checkout. ``stripe``: Stripe-hosted
    Checkout and Customer Portal (payment methods, invoices, billing history live in Stripe);
    startup refuses a missing or invalid Stripe configuration.

Billing source (``organizations.billing_source``)
    ``manual`` organizations are changed only by the platform admin; Stripe events about them are
    recorded as ``ignored_manual`` and never applied (a completed checkout is the one exception:
    it is how an organization moves to ``stripe``). Platform plan assignment sets ``manual``.

Subscription status → access (``STATUS_ACCESS``)
    trialing, active          → the plan mapped from the subscription's prices
    past_due                  → keep the plan, grace period of ``GRACE_DAYS`` from the first failure
    unpaid, canceled, incomplete_expired, paused → starter
    incomplete                → no change (first payment not done yet)
    Grace expiry (maintenance) → starter. Payment recovered → grace cleared.
"""

from __future__ import annotations

from datetime import timedelta

from app.core.ticket_policy import TicketRuleError

BILLING_MODES = ("manual", "stripe")
BILLING_SOURCES = ("manual", "stripe")
CHANGE_SOURCES = ("platform", "stripe", "system")

SUBSCRIPTION_STATUSES = (
    "trialing", "active", "past_due", "unpaid", "canceled", "incomplete", "incomplete_expired", "paused",
)
ACCESS_PLAN = "plan"        # the mapped plan
ACCESS_GRACE = "grace"      # keep the plan, start/keep the grace period
ACCESS_DOWNGRADE = "starter"
ACCESS_NONE = "no_change"
STATUS_ACCESS = {
    "trialing": ACCESS_PLAN,
    "active": ACCESS_PLAN,
    "past_due": ACCESS_GRACE,
    "unpaid": ACCESS_DOWNGRADE,
    "canceled": ACCESS_DOWNGRADE,
    "incomplete_expired": ACCESS_DOWNGRADE,
    "paused": ACCESS_DOWNGRADE,
    "incomplete": ACCESS_NONE,
}
FALLBACK_PLAN = "starter"
GRACE_DAYS = 7
GRACE = timedelta(days=GRACE_DAYS)
GRACE_EXTENSION_MAX = timedelta(days=90)

# Highest wins when a subscription has several mapped items.
PLAN_RANK = {"starter": 1, "pro": 2, "enterprise": 3}

# Stripe events.
EV_PROCESSED = "processed"
EV_DUPLICATE = "duplicate"
EV_STALE = "stale"
EV_IGNORED_MANUAL = "ignored_manual"
EV_IGNORED_UNHANDLED = "ignored_unhandled"
EV_FAILED = "failed"
EVENT_STATUSES = (EV_PROCESSED, EV_DUPLICATE, EV_STALE, EV_IGNORED_MANUAL, EV_IGNORED_UNHANDLED, EV_FAILED)
SUBSCRIPTION_EVENTS = (
    "customer.subscription.created",
    "customer.subscription.updated",
    "customer.subscription.deleted",
    "customer.subscription.paused",
    "customer.subscription.resumed",
)
HANDLED_EVENTS = ("checkout.session.completed", *SUBSCRIPTION_EVENTS, "invoice.payment_failed", "invoice.paid")
STRIPE_EVENT_RETENTION_DAYS = 90

# Usage alerts (stored in usage_alerts, once per organization, period, metric and threshold).
MONTHLY_METRICS = ("tickets", "api_requests", "ai_runs")
ALERT_THRESHOLDS = (80, 100)
SOFT_OVERAGE = "soft_overage"
OVER_LIMIT = "over_limit"
AI_COST = "ai_cost"
INBOUND_SOFT_OVERAGE_PERCENT = 10


def soft_limit(limit: int) -> int:
    """Inbound channels (widget, Gmail, Outlook) may go 10 % (at least 1) over the monthly ticket
    limit. A limit of 0 means no tickets at all, so it has no overage."""
    if limit <= 0:
        return 0
    return limit + max(1, limit * INBOUND_SOFT_OVERAGE_PERCENT // 100)


def threshold_count(limit: int, percent: int) -> int:
    """Smallest usage that reaches ``percent`` of ``limit`` (ceil)."""
    return max(1, -(-limit * percent // 100))


MESSAGES = {
    "billing_not_enabled": "Online billing is not enabled. Contact us to change your plan.",
    "invalid_signature": "Invalid Stripe signature.",
    "plan_not_assignable": "This plan is a legacy plan and can't be assigned any more.",
    "invalid_plan": "Unknown plan.",
    "plan_not_available": "This plan can't be bought online.",
    "use_billing_portal": "Your organization already has a subscription. Use Manage billing to change it.",
    "billing_not_linked": "This organization has no Stripe customer yet.",
    "stripe_unavailable": "Stripe could not be reached. Try again in a moment.",
    "invalid_billing_source": "billing_source must be manual or stripe.",
    "invalid_grace_until": "grace_until must be in the future and at most 90 days away.",
    "not_past_due": "Grace can only be extended for an organization whose subscription is past due.",
    "ai_run_limit_exceeded": "Your organization has used its monthly AI runs. AI resumes next month or with a higher plan.",
    "support_unavailable": "Support is temporarily unavailable. Please try again later.",
    "organization_unavailable": "This organization can't change billing right now.",
}


class BillingRuleError(TicketRuleError):
    """Rendered as {"detail": {"code", "message", ...}} by the rule-error handler."""

    def __init__(self, code: str, status_code: int = 422, message: str | None = None, *,
                 headers: dict | None = None, **extra):
        super().__init__(code, status_code, message or MESSAGES.get(code, code), **extra)
        self.headers = headers


class StripeEventError(Exception):
    """A permanent problem with one Stripe event: recorded as failed, answered 200 (no retry)."""

    def __init__(self, code: str, detail: str = "", *, organization_id: str | None = None):
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.organization_id = organization_id


def parse_price_map(raw: str | None) -> dict[str, str]:
    """``price_id:plan,…`` → {price_id: plan}. ValueError on a malformed pair or a plan that is
    unknown, legacy or otherwise not assignable."""
    from app.services.billing_service import ASSIGNABLE_PLANS, LEGACY_PLANS

    out: dict[str, str] = {}
    for pair in (raw or "").split(","):
        pair = pair.strip()
        if not pair:
            continue
        if ":" not in pair:
            raise ValueError(f"STRIPE_PRICE_TO_PLAN entry {pair!r} must be price_id:plan")
        price_id, plan = (part.strip() for part in pair.split(":", 1))
        if not price_id:
            raise ValueError("STRIPE_PRICE_TO_PLAN has an empty price id")
        if plan in LEGACY_PLANS:
            raise ValueError(f"STRIPE_PRICE_TO_PLAN maps {price_id} to legacy plan {plan!r}")
        if plan not in ASSIGNABLE_PLANS:
            raise ValueError(f"STRIPE_PRICE_TO_PLAN maps {price_id} to unknown plan {plan!r}")
        out[price_id] = plan
    return out


def check_billing_config(settings) -> None:
    """Startup check. Stripe mode needs the secret key, the webhook secret and a valid price map."""
    mode = (getattr(settings, "BILLING_MODE", "manual") or "manual").lower()
    if mode not in BILLING_MODES:
        raise RuntimeError("BILLING_MODE must be 'manual' or 'stripe'")
    if mode != "stripe":
        return
    missing = [name for name in ("STRIPE_SECRET_KEY", "STRIPE_WEBHOOK_SECRET", "STRIPE_PRICE_TO_PLAN")
               if not (getattr(settings, name, "") or "").strip()]
    if missing:
        raise RuntimeError(f"BILLING_MODE=stripe requires {', '.join(missing)}")
    try:
        prices = parse_price_map(settings.STRIPE_PRICE_TO_PLAN)
    except ValueError as exc:
        raise RuntimeError(f"BILLING_MODE=stripe: {exc}") from exc
    if not prices:
        raise RuntimeError("BILLING_MODE=stripe requires at least one STRIPE_PRICE_TO_PLAN entry")
    try:
        import stripe  # noqa: F401
    except ImportError as exc:
        raise RuntimeError("BILLING_MODE=stripe requires the 'stripe' package") from exc


# ── Published counting rules (doc 19 stage 9) ────────────────────────────────
# Served with GET /usage/limits and shown on the usage page. Each sentence states what the code
# does (billing_service, usage_service, usage_policy); change both together.
COUNTING_RULES: tuple[dict[str, str], ...] = (
    {"metric": "period", "rule": "Monthly limits use UTC calendar months and reset at 00:00 UTC on the 1st."},
    {"metric": "tickets", "rule": "Every production ticket counts once when it is created, from any channel "
                                  "(portal, API, widget, email). Test tickets, replies, status changes, "
                                  "merges and deletions don't change the count."},
    {"metric": "tickets", "rule": "Widget and email tickets may go up to 10% over the monthly ticket limit "
                                  "(at least 1). Past that, emails are kept and turned into tickets, oldest "
                                  "first, as soon as the limit allows; the widget asks visitors to try later."},
    {"metric": "api_requests", "rule": "Every /v1 request made with a production key counts, including 4xx "
                                       "answers. 5xx errors and 429 refusals don't count, and test keys "
                                       "never count. A request is counted when it is admitted, so the "
                                       "monthly limit is never exceeded."},
    {"metric": "ai_runs", "rule": "Every AI run on a production ticket counts when it starts; a run that "
                                  "fails or doesn't complete gives its unit back. Runs on test tickets "
                                  "don't count. Automatic replies are skipped (noted on the ticket) when "
                                  "the limit is reached."},
    {"metric": "knowledge_docs", "rule": "Documents count in both environments until they are deleted. A new "
                                         "version of a document doesn't count as a new document."},
    {"metric": "seats", "rule": "Seats are active members plus pending, unexpired invitations."},
    {"metric": "api_rate_limit", "rule": "Requests per minute per organization and environment; a short-term "
                                         "limit, not a monthly total."},
    {"metric": "over_limit", "rule": "Lowering a plan or a limit never deletes anything: existing tickets, "
                                     "documents and members keep working, and only new usage is refused."},
)
