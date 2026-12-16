"""Billing, plans and limits business rules (doc 19).

Billing mode and Stripe config, the single plan-change rule, Stripe webhook processing (signed
payloads built with a test secret; the stripe SDK's network calls are monkeypatched — no real
Stripe call, no live key), the strict monthly API quota, the knowledge-document limit, the
AI-run limit and cost alert, over-limit behaviour (alerts, inbound soft overage, quota-blocked
emails), the production rate limiter and the platform/company separation. No real email is
sent: the billing notice sender is monkeypatched.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select, text

from app.core import billing_policy as bp
from app.core import usage_policy as up
from app.core.config import settings
from app.models.api_request_log import ApiRequestLogORM
from app.models.audit import AuditLogORM, NotificationORM
from app.models.billing import StripeEventORM, UsageAlertORM
from app.models.org import OrganizationORM
from app.models.platform_admin import PlatformAuditLogORM
from app.services import billing_service, usage_service
from platform_support import platform_headers, platform_token  # noqa: E402  (doc 20)

PW = "Password123!"
WHSEC = "whsec_test_only_not_a_real_secret"
PRICES = "price_starter:starter,price_pro:pro,price_ent:enterprise"


# ── helpers ──────────────────────────────────────────────────────────────────

def H(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def K(key: str) -> dict:
    return {"X-API-Key": key}


def code(resp) -> str | None:
    d = resp.json().get("detail")
    return d.get("code") if isinstance(d, dict) else None


def run(coro):
    return asyncio.run(coro)


def signup(client, org_name: str, email: str) -> dict:
    r = client.post("/organizations", json={
        "org_name": org_name, "admin_email": email, "admin_name": "Owner", "password": PW,
    })
    assert r.status_code == 201, r.text
    return r.json()


@pytest.fixture()
def outbox(monkeypatch):
    sent: list[dict] = []
    monkeypatch.setattr("app.api.invitations.send_invitation_email", lambda **kw: sent.append(kw) or True)
    monkeypatch.setattr("app.api.invitations.is_email_configured", lambda: True)
    return sent


@pytest.fixture(autouse=True)
def notices(monkeypatch):
    """Billing notice emails (sent after commit) are captured, never sent."""
    sent: list[dict] = []

    def _send(to, org_name, subject, body, link=None):
        sent.append({"to": to, "org": org_name, "subject": subject, "body": body})
        return True
    monkeypatch.setattr("app.services.email_sender.send_billing_notice_email", _send)
    return sent


@pytest.fixture(autouse=True)
def _no_celery(monkeypatch):
    monkeypatch.setattr(settings, "REDIS_URL", None)


def join(client, admin_token, outbox, email, role) -> dict:
    r = client.post("/invitations", json={"email": email, "role": role}, headers=H(admin_token))
    assert r.status_code == 201, r.text
    r = client.post("/invitations/accept", json={"token": outbox[-1]["plain_token"], "name": role.title(), "password": PW})
    assert r.status_code == 200, r.text
    return r.json()


@pytest.fixture()
def org(client, outbox):
    owner = signup(client, "Acme", "owner@acme.example.com")
    dev = join(client, owner["access_token"], outbox, "dev@acme.example.com", "developer")
    return {"id": owner["organization_id"], "h": H(owner["access_token"]), "dev_h": H(dev["access_token"]),
            "owner_id": owner.get("user_id") or owner.get("user", {}).get("id")}




def api_key(client, org, env="production", scopes=("tickets:read", "tickets:write", "customers:read")) -> str:
    r = client.post("/api-keys", json={"name": f"k-{env}", "environment": env, "scopes": list(scopes)},
                    headers=org["h"])
    assert r.status_code == 201, r.text
    return r.json()["key"]


def sql(session_factory, statement, **params):
    async def _go():
        async with session_factory() as db:
            await db.execute(text(statement), params)
            await db.commit()
    run(_go())


def count(session_factory, model, *where):
    async def _go():
        async with session_factory() as db:
            return (await db.execute(select(func.count()).select_from(model).where(*where))).scalar_one()
    return run(_go())


def get_org(session_factory, org_id) -> OrganizationORM:
    async def _go():
        async with session_factory() as db:
            return await db.get(OrganizationORM, org_id)
    return run(_go())


def record(session_factory, org_id):
    async def _go():
        async with session_factory() as db:
            return await usage_service.read_record(db, org_id, up.current_period())
    return run(_go())


def set_usage(session_factory, org_id, **counters):
    async def _go():
        async with session_factory() as db:
            await usage_service._insert_record_if_missing(db, org_id, up.current_period())
            await db.commit()
    run(_go())
    sets = ", ".join(f"{k} = :{k}" for k in counters)
    sql(session_factory, f"UPDATE usage_records SET {sets} WHERE organization_id = :o AND period = :p",
        o=org_id, p=up.current_period(), **counters)


def cap(client, org, **limits):
    r = client.patch("/settings/plan", json=limits, headers=org["h"])
    assert r.status_code == 200, r.text
    return r.json()


def limits_items(client, org) -> dict:
    return {i["metric"]: i for i in client.get("/usage/limits", headers=org["h"]).json()["items"]}


# ── Stripe helpers ───────────────────────────────────────────────────────────

@pytest.fixture()
def stripe_mode(monkeypatch):
    monkeypatch.setattr(settings, "BILLING_MODE", "stripe")
    monkeypatch.setattr(settings, "STRIPE_WEBHOOK_SECRET", WHSEC)
    monkeypatch.setattr(settings, "STRIPE_PRICE_TO_PLAN", PRICES)
    monkeypatch.setattr(settings, "STRIPE_SECRET_KEY", "")  # no fetch unless a test sets one


def signed(event: dict, secret: str = WHSEC) -> tuple[bytes, dict]:
    payload = json.dumps(event).encode()
    ts = int(time.time())
    sig = hmac.new(secret.encode(), f"{ts}.".encode() + payload, hashlib.sha256).hexdigest()
    return payload, {"stripe-signature": f"t={ts},v1={sig}", "content-type": "application/json"}


_seq = {"n": 0}


def event(etype: str, obj: dict, *, created: int | None = None, event_id: str | None = None) -> dict:
    _seq["n"] += 1
    return {"id": event_id or f"evt_test_{_seq['n']}_{int(time.time() * 1000)}", "object": "event",
            "type": etype, "created": created or int(time.time()), "data": {"object": obj}}


def sub(org_id, status="active", prices=("price_pro",), sub_id="sub_1", customer="cus_1") -> dict:
    return {"id": sub_id, "object": "subscription", "customer": customer, "status": status,
            "metadata": {"organization_id": org_id},
            "items": {"data": [{"price": {"id": p}} for p in prices]},
            "current_period_end": int(time.time()) + 30 * 86400}


def deliver(client, ev: dict):
    payload, headers = signed(ev)
    return client.post("/stripe/webhook", content=payload, headers=headers)


def link_stripe(client, org_id, customer="cus_1"):
    """checkout.session.completed: links the customer and moves billing_source to stripe."""
    r = deliver(client, event("checkout.session.completed", {
        "id": "cs_1", "object": "checkout.session", "client_reference_id": org_id, "customer": customer,
        "subscription": "sub_1", "metadata": {"organization_id": org_id},
    }, created=int(time.time()) - 600))
    assert r.status_code == 200 and r.json()["status"] == "processed", r.text


# ── Mode and config ──────────────────────────────────────────────────────────

def test_manual_mode_webhook_returns_501(client, org, session_factory):
    payload, headers = signed(event("customer.subscription.updated", sub(org["id"])))
    r = client.post("/stripe/webhook", content=payload, headers=headers)
    assert r.status_code == 501 and code(r) == "billing_not_enabled"
    assert count(session_factory, StripeEventORM) == 0


def _cfg(**kw):
    base = {"BILLING_MODE": "stripe", "STRIPE_SECRET_KEY": "sk_test_x", "STRIPE_WEBHOOK_SECRET": WHSEC,
            "STRIPE_PRICE_TO_PLAN": PRICES}
    base.update(kw)
    return SimpleNamespace(**base)


@pytest.mark.parametrize("override, fragment", [
    ({"STRIPE_SECRET_KEY": ""}, "STRIPE_SECRET_KEY"),
    ({"STRIPE_WEBHOOK_SECRET": ""}, "STRIPE_WEBHOOK_SECRET"),
    ({"STRIPE_PRICE_TO_PLAN": ""}, "STRIPE_PRICE_TO_PLAN"),
    ({"STRIPE_PRICE_TO_PLAN": "price_x:growth"}, "legacy"),
    ({"STRIPE_PRICE_TO_PLAN": "price_x:platinum"}, "unknown"),
    ({"STRIPE_PRICE_TO_PLAN": "no-colon"}, "price_id:plan"),
    ({"BILLING_MODE": "paypal"}, "BILLING_MODE"),
])
def test_stripe_mode_refuses_to_start_with_missing_or_invalid_config(override, fragment):
    with pytest.raises(RuntimeError) as exc:
        bp.check_billing_config(_cfg(**override))
    assert fragment in str(exc.value)


def test_valid_stripe_config_and_manual_mode_start(monkeypatch):
    bp.check_billing_config(_cfg())
    bp.check_billing_config(SimpleNamespace(BILLING_MODE="manual", STRIPE_SECRET_KEY="", STRIPE_WEBHOOK_SECRET="",
                                            STRIPE_PRICE_TO_PLAN=""))
    from app import main
    monkeypatch.setattr(settings, "BILLING_MODE", "stripe")
    monkeypatch.setattr(settings, "STRIPE_SECRET_KEY", "")
    with pytest.raises(RuntimeError):
        main._assert_billing_config()


def test_price_map_rejects_legacy_and_unknown_plans():
    assert bp.parse_price_map(PRICES) == {"price_starter": "starter", "price_pro": "pro", "price_ent": "enterprise"}
    for bad in ("price_a:business", "price_a:growth", "price_a:gold", ":pro"):
        with pytest.raises(ValueError):
            bp.parse_price_map(bad)


# ── The one plan-change rule ─────────────────────────────────────────────────

def test_change_plan_is_the_same_for_platform_and_stripe(client, org, outbox, session_factory):
    other = signup(client, "Beta", "owner@beta.example.com")
    ph = platform_headers(client)
    # Both organizations get every override set by the platform and a company cap.
    every = {k: 7 for k in billing_service.LIMIT_KEYS}
    for oid, h in ((org["id"], org["h"]), (other["organization_id"], H(other["access_token"]))):
        r = client.post(f"/platform-admin/api/companies/{oid}/limits", json={"limits": every, "reason": "set up (doc 20)"},
                        headers=ph)
        assert r.status_code == 200, r.text
        assert client.patch("/settings/plan", json={"max_knowledge_docs": 3}, headers=h).status_code == 200

    r = client.post(f"/platform-admin/api/companies/{org['id']}/plan", json={"plan": "pro", "reason": "upgrade (doc 20)"},
                    headers=ph)
    assert r.status_code == 200, r.text

    async def _stripe_change():
        async with session_factory() as db:
            o = await db.get(OrganizationORM, other["organization_id"])
            await billing_service.change_plan(db, o, "pro", source="stripe", actor="evt_x", reason="subscription active")
            await db.commit()
    run(_stripe_change())

    async def _breakdown(oid):
        async with session_factory() as db:
            return await billing_service.get_limit_breakdown(db, oid)
    a, b = run(_breakdown(org["id"])), run(_breakdown(other["organization_id"]))
    assert a["overrides"] == b["overrides"] == {k: None for k in billing_service.LIMIT_KEYS}  # ALL reset
    assert a["entitlements"] == b["entitlements"] == billing_service.PLAN_LIMITS["pro"]
    assert a["self_limits"] == b["self_limits"] == {"max_knowledge_docs": 3}  # caps kept
    assert a["effective"]["max_knowledge_docs"] == 3
    # audit: platform action in platform_audit_logs, Stripe in audit_logs with actor_type stripe
    assert count(session_factory, PlatformAuditLogORM, PlatformAuditLogORM.action == "company.plan_change",
                 PlatformAuditLogORM.company_id == org["id"]) == 1
    rows = run(_audits(session_factory, other["organization_id"], "organization.plan_changed"))
    assert len(rows) == 1 and rows[0].actor_type == "stripe"
    assert rows[0].metadata_json["before"]["plan"] == "starter" and rows[0].metadata_json["after"]["plan"] == "pro"
    assert get_org(session_factory, org["id"]).status == "active"


async def _audits(session_factory, org_id, action):
    async with session_factory() as db:
        return (await db.execute(select(AuditLogORM).where(AuditLogORM.organization_id == org_id,
                                                           AuditLogORM.action == action))).scalars().all()


def test_change_plan_refuses_legacy_and_unknown(client, org, session_factory):
    async def _go(plan):
        async with session_factory() as db:
            o = await db.get(OrganizationORM, org["id"])
            await billing_service.change_plan(db, o, plan, source="system", actor="t", reason="t")
    for plan, expected in (("growth", "plan_not_assignable"), ("gold", "invalid_plan")):
        with pytest.raises(bp.BillingRuleError) as exc:
            run(_go(plan))
        assert exc.value.code == expected


def test_platform_assignment_sets_manual_and_stripe_events_are_ignored(client, org, session_factory, stripe_mode):
    ph = platform_headers(client)
    link_stripe(client, org["id"])
    assert get_org(session_factory, org["id"]).billing_source == "stripe"
    r = client.post(f"/platform-admin/api/companies/{org['id']}/plan", json={"plan": "enterprise", "reason": "signed deal"},
                    headers=ph)
    assert r.status_code == 200 and r.json()["billing_source"] == "manual"
    r = deliver(client, event("customer.subscription.updated", sub(org["id"], "canceled")))
    assert r.status_code == 200 and r.json()["status"] == "ignored_manual"
    o = get_org(session_factory, org["id"])
    assert o.plan == "enterprise" and o.subscription_status is None
    # the platform can switch it back (audited, with a reason)
    r = client.post(f"/platform-admin/api/companies/{org['id']}/billing/source",
                    json={"billing_source": "stripe", "reason": "back to Stripe"}, headers=ph)
    assert r.status_code == 200 and r.json()["billing"]["billing_source"] == "stripe"
    assert count(session_factory, PlatformAuditLogORM,
                 PlatformAuditLogORM.action == "company.billing_source_changed") == 1
    r = client.post(f"/platform-admin/api/companies/{org['id']}/billing/source",
                    json={"billing_source": "paypal", "reason": "nope nope (doc 20)"}, headers=ph)
    assert r.status_code == 422 and code(r) == "invalid_billing_source"


def test_over_limit_evaluation_after_a_plan_change(client, org, session_factory, notices):
    ph = platform_headers(client)
    client.post(f"/platform-admin/api/companies/{org['id']}/plan", json={"plan": "pro", "reason": "upgrade (doc 20)"}, headers=ph)
    set_usage(session_factory, org["id"], tickets_created=700)
    notices.clear()
    r = client.post(f"/platform-admin/api/companies/{org['id']}/plan", json={"plan": "starter", "reason": "downgrade (doc 20)"},
                    headers=ph)
    assert r.status_code == 200 and "tickets" in r.json()["over_limits"]
    types = {n.type for n in run(_notifications(session_factory, org["id"]))}
    assert {"usage.tickets.80", "usage.tickets.100"} <= types
    assert any("limit reached" in n["subject"] for n in notices)  # emailed after commit
    # members (seats) over the new limit: notified once, nobody deactivated
    client.post(f"/platform-admin/api/companies/{org['id']}/limits",
                json={"limits": {"max_members": 1}, "reason": "lower seats"}, headers=ph)
    assert "usage.seats.over_limit" in {n.type for n in run(_notifications(session_factory, org["id"]))}
    assert client.get("/tickets", headers=org["dev_h"]).status_code == 200  # still has access


async def _notifications(session_factory, org_id):
    async with session_factory() as db:
        return (await db.execute(select(NotificationORM).where(NotificationORM.organization_id == org_id))).scalars().all()


# ── Stripe processing ────────────────────────────────────────────────────────

def test_bad_or_missing_signature_is_400(client, org, stripe_mode):
    payload, headers = signed(event("customer.subscription.updated", sub(org["id"])), secret="whsec_wrong")
    r = client.post("/stripe/webhook", content=payload, headers=headers)
    assert r.status_code == 400 and code(r) == "invalid_signature"
    r = client.post("/stripe/webhook", content=payload, headers={"content-type": "application/json"})
    assert r.status_code == 400


def test_duplicate_event_is_applied_once(client, org, session_factory, stripe_mode):
    link_stripe(client, org["id"])
    ev = event("customer.subscription.updated", sub(org["id"], "active", ("price_pro",)))
    first, second = deliver(client, ev), deliver(client, ev)
    assert first.json()["status"] == "processed" and second.json()["status"] == "duplicate"
    assert get_org(session_factory, org["id"]).plan == "pro"
    assert len(run(_audits(session_factory, org["id"], "organization.plan_changed"))) == 1
    assert count(session_factory, StripeEventORM, StripeEventORM.event_id == ev["id"]) == 1


def test_stale_subscription_event_is_ignored(client, org, session_factory, stripe_mode):
    link_stripe(client, org["id"])
    now = int(time.time())
    assert deliver(client, event("customer.subscription.updated", sub(org["id"], "active", ("price_ent",)),
                                 created=now)).json()["status"] == "processed"
    r = deliver(client, event("customer.subscription.updated", sub(org["id"], "active", ("price_pro",)),
                              created=now - 120))
    assert r.json()["status"] == "stale"
    assert get_org(session_factory, org["id"]).plan == "enterprise"


def test_all_items_are_read_and_the_highest_plan_wins(client, org, session_factory, stripe_mode):
    link_stripe(client, org["id"])
    r = deliver(client, event("customer.subscription.created",
                              sub(org["id"], "active", ("price_starter", "price_unknown_addon", "price_pro"))))
    assert r.json()["status"] == "processed"
    assert get_org(session_factory, org["id"]).plan == "pro"


def test_unknown_organization_or_price_fails_with_200_and_is_listed(client, org, session_factory, stripe_mode):
    link_stripe(client, org["id"])
    r = deliver(client, event("customer.subscription.updated",
                              sub("ORG-DOES-NOT-EXIST", customer="cus_unknown")))
    assert r.status_code == 200 and r.json() == {**r.json(), "status": "failed", "error_code": "unknown_organization"}
    r = deliver(client, event("customer.subscription.updated", sub(org["id"], prices=("price_unknown",))))
    assert r.status_code == 200 and r.json()["error_code"] == "unknown_price"
    r = deliver(client, event("customer.subscription.updated", {"id": "sub_x", "status": "active"}))
    assert r.status_code == 200 and r.json()["error_code"] == "missing_metadata"
    assert get_org(session_factory, org["id"]).plan == "starter"
    ph = platform_headers(client)
    page = client.get("/platform-admin/api/billing/stripe-events?status=failed", headers=ph).json()
    assert page["total"] == 3 and {i["error_code"] for i in page["items"]} == {
        "unknown_organization", "unknown_price", "missing_metadata"}
    assert client.get("/platform-admin/api/billing/stripe-events", headers=H(org["h"]["Authorization"][7:])).status_code == 401


def test_unhandled_event_type_is_recorded(client, org, stripe_mode):
    r = deliver(client, event("customer.created", {"id": "cus_9"}))
    assert r.status_code == 200 and r.json()["status"] == "ignored_unhandled"


def test_transient_database_error_returns_500_so_stripe_retries(client, org, session_factory, stripe_mode, monkeypatch):
    from sqlalchemy.exc import OperationalError

    link_stripe(client, org["id"])

    async def _boom(*a, **kw):
        raise OperationalError("UPDATE organizations", {}, Exception("connection reset"))
    ev = event("customer.subscription.updated", sub(org["id"], "active", ("price_pro",)))
    monkeypatch.setattr("app.services.stripe_webhook.process_event", _boom)
    r = deliver(client, ev)
    assert r.status_code == 500 and code(r) == "temporary_failure"
    assert count(session_factory, StripeEventORM, StripeEventORM.event_id == ev["id"]) == 0  # rolled back
    monkeypatch.undo()
    monkeypatch.setattr(settings, "BILLING_MODE", "stripe")
    monkeypatch.setattr(settings, "STRIPE_WEBHOOK_SECRET", WHSEC)
    monkeypatch.setattr(settings, "STRIPE_PRICE_TO_PLAN", PRICES)
    monkeypatch.setattr(settings, "REDIS_URL", None)
    assert deliver(client, ev).json()["status"] == "processed"  # Stripe's retry applies it
    assert get_org(session_factory, org["id"]).plan == "pro"


@pytest.mark.parametrize("status, plan, grace", [
    ("trialing", "pro", False),
    ("active", "pro", False),
    ("past_due", "enterprise", True),
    ("unpaid", "starter", False),
    ("canceled", "starter", False),
    ("incomplete_expired", "starter", False),
    ("paused", "starter", False),
    ("incomplete", "enterprise", False),
])
def test_subscription_status_mapping(client, org, session_factory, stripe_mode, status, plan, grace):
    link_stripe(client, org["id"])
    now = int(time.time())
    deliver(client, event("customer.subscription.created", sub(org["id"], "active", ("price_ent",)), created=now - 60))
    assert get_org(session_factory, org["id"]).plan == "enterprise"
    r = deliver(client, event("customer.subscription.updated", sub(org["id"], status, ("price_pro",)), created=now))
    assert r.json()["status"] == "processed", r.text
    o = get_org(session_factory, org["id"])
    assert o.plan == plan and o.subscription_status == status
    assert (o.grace_until is not None) is grace
    assert o.status == "active"  # suspension is separate


def test_subscription_deleted_moves_to_starter(client, org, session_factory, stripe_mode):
    link_stripe(client, org["id"])
    deliver(client, event("customer.subscription.created", sub(org["id"], "active", ("price_pro",)),
                          created=int(time.time()) - 5))
    r = deliver(client, event("customer.subscription.deleted", sub(org["id"], "canceled", ("price_pro",))))
    assert r.json()["status"] == "processed"
    assert get_org(session_factory, org["id"]).plan == "starter"


def test_payment_failed_starts_grace_and_invoice_paid_clears_it(client, org, session_factory, stripe_mode, notices):
    link_stripe(client, org["id"])
    now = int(time.time())
    deliver(client, event("customer.subscription.created", sub(org["id"], "active", ("price_pro",)), created=now - 100))
    deliver(client, event("customer.subscription.updated", sub(org["id"], "past_due", ("price_pro",)), created=now - 50))
    o = get_org(session_factory, org["id"])
    assert o.plan == "pro" and o.grace_until is not None
    assert abs((o.grace_until - datetime.fromtimestamp(now - 50, UTC).replace(tzinfo=None)) - timedelta(days=7)) < timedelta(seconds=2)
    assert any(n["subject"] == "Payment failed" for n in notices)
    assert any(n.type == "billing.past_due" for n in run(_notifications(session_factory, org["id"])))
    # a second failure doesn't move the grace end
    first_grace = o.grace_until
    invoice = {"id": "in_1", "object": "invoice", "customer": "cus_1", "subscription": "sub_1",
               "metadata": {}}
    deliver(client, event("invoice.payment_failed", invoice, created=now - 10))
    assert get_org(session_factory, org["id"]).grace_until == first_grace
    r = deliver(client, event("invoice.paid", invoice, created=now))
    assert r.json()["status"] == "processed"
    o = get_org(session_factory, org["id"])
    assert o.grace_until is None and o.subscription_status == "active" and o.plan == "pro"


def test_grace_expiry_moves_to_starter(client, org, session_factory, stripe_mode, notices):
    from app.services import stripe_webhook as sw

    link_stripe(client, org["id"])
    now = int(time.time())
    deliver(client, event("customer.subscription.created", sub(org["id"], "active", ("price_pro",)), created=now - 100))
    deliver(client, event("customer.subscription.updated", sub(org["id"], "past_due", ("price_pro",)), created=now))

    async def _expire(at):
        async with session_factory() as db:
            return await sw.expire_grace_periods(db, now=at)
    assert run(_expire(datetime.utcnow() + timedelta(days=6))) == 0  # still in grace
    assert run(_expire(datetime.utcnow() + timedelta(days=8))) == 1
    o = get_org(session_factory, org["id"])
    assert o.plan == "starter" and o.grace_until is None and o.billing_source == "stripe"
    rows = run(_audits(session_factory, org["id"], "organization.plan_changed"))
    assert rows[-1].actor_type == "system" and rows[-1].metadata_json["actor"] == "grace_expiry"
    assert any(n["subject"] == "Grace period ended" for n in notices)


def test_platform_grace_extension(client, org, session_factory, stripe_mode):
    ph = platform_headers(client)
    url = f"/platform-admin/api/companies/{org['id']}/billing/grace"
    future = (datetime.utcnow() + timedelta(days=20)).isoformat()
    r = client.post(url, json={"grace_until": future, "reason": "customer asked"}, headers=ph)
    assert r.status_code == 409 and code(r) == "not_past_due"
    link_stripe(client, org["id"])
    deliver(client, event("customer.subscription.updated", sub(org["id"], "past_due", ("price_pro",))))
    for bad in ((datetime.utcnow() - timedelta(days=1)).isoformat(), (datetime.utcnow() + timedelta(days=120)).isoformat()):
        r = client.post(url, json={"grace_until": bad, "reason": "customer asked"}, headers=ph)
        assert r.status_code == 422 and code(r) == "invalid_grace_until"
    r = client.post(url, json={"grace_until": future, "reason": "customer asked"}, headers=ph)
    assert r.status_code == 200, r.text
    assert get_org(session_factory, org["id"]).grace_until.date() == datetime.fromisoformat(future).date()
    assert count(session_factory, PlatformAuditLogORM, PlatformAuditLogORM.action == "company.grace_extended",
                 PlatformAuditLogORM.outcome == "success") == 1  # doc 20: refusals are audited too


def test_checkout_completion_links_customer_and_sets_stripe(client, org, session_factory, stripe_mode):
    r = deliver(client, event("checkout.session.completed", {
        "id": "cs_9", "object": "checkout.session", "client_reference_id": org["id"], "customer": "cus_77",
        "subscription": "sub_77", "metadata": {}}))
    assert r.json()["status"] == "processed"
    o = get_org(session_factory, org["id"])
    assert o.billing_source == "stripe" and o.stripe_customer_id == "cus_77" and o.stripe_subscription_id == "sub_77"
    # later events find the organization by its customer id alone
    r = deliver(client, event("customer.subscription.created", {**sub(org["id"], "trialing", ("price_pro",), "sub_77",
                                                                      "cus_77"), "metadata": {}}))
    assert r.json()["status"] == "processed" and get_org(session_factory, org["id"]).plan == "pro"
    # the same customer can't be linked to a second organization
    other = signup(client, "Beta", "owner@beta.example.com")
    r = deliver(client, event("checkout.session.completed", {
        "id": "cs_10", "object": "checkout.session", "client_reference_id": other["organization_id"],
        "customer": "cus_77", "metadata": {"organization_id": other["organization_id"]}}))
    assert r.json()["error_code"] == "customer_conflict"


def test_checkout_and_portal_are_owner_only(client, org, outbox, session_factory, stripe_mode, monkeypatch):
    import stripe

    calls: list[dict] = []
    monkeypatch.setattr(stripe.checkout.Session, "create",
                        lambda **kw: calls.append(kw) or {"url": "https://checkout.stripe.test/c/1"})
    monkeypatch.setattr(stripe.billing_portal.Session, "create",
                        lambda **kw: calls.append(kw) or {"url": "https://billing.stripe.test/p/1"})
    owner_token = org["h"]["Authorization"][7:]
    admin = join(client, owner_token, outbox, "admin2@acme.example.com", "admin")
    assert client.post("/billing/checkout", json={"plan": "pro"}, headers=org["dev_h"]).status_code == 403
    r = client.post("/billing/checkout", json={"plan": "pro"}, headers=H(admin["access_token"]))
    assert r.status_code == 403 and code(r) == "owner_required"
    r = client.post("/billing/checkout", json={"plan": "growth"}, headers=org["h"])
    assert r.status_code == 422 and code(r) == "plan_not_available"
    r = client.post("/billing/checkout", json={"plan": "pro"}, headers=org["h"])
    assert r.status_code == 200 and r.json()["url"].startswith("https://checkout.stripe.test")
    assert calls[-1]["client_reference_id"] == org["id"] and calls[-1]["metadata"] == {"organization_id": org["id"]}
    assert calls[-1]["line_items"] == [{"price": "price_pro", "quantity": 1}]
    assert calls[-1]["subscription_data"]["metadata"]["organization_id"] == org["id"]
    r = client.post("/billing/portal", headers=org["h"])
    assert r.status_code == 409 and code(r) == "billing_not_linked"
    link_stripe(client, org["id"], customer="cus_42")
    assert client.post("/billing/portal", headers=H(admin["access_token"])).status_code == 403
    r = client.post("/billing/portal", headers=org["h"])
    assert r.status_code == 200 and calls[-1]["customer"] == "cus_42"
    # a live subscription changes plan through the portal, not a second checkout
    deliver(client, event("customer.subscription.created", sub(org["id"], "active", ("price_pro",), customer="cus_42")))
    r = client.post("/billing/checkout", json={"plan": "enterprise"}, headers=org["h"])
    assert r.status_code == 409 and code(r) == "use_billing_portal"
    # Stripe failure → 502, never 500
    monkeypatch.setattr(stripe.billing_portal.Session, "create", lambda **kw: (_ for _ in ()).throw(RuntimeError("down")))
    r = client.post("/billing/portal", headers=org["h"])
    assert r.status_code == 502 and code(r) == "stripe_unavailable"


def test_billing_endpoints_in_manual_mode(client, org):
    r = client.get("/billing", headers=org["dev_h"])
    assert r.status_code == 200
    body = r.json()
    assert body["billing_source"] == "manual" and body["billing_mode"] == "manual" and body["contact"]["url"]
    assert body["can_manage"] is False
    for path, payload in (("/billing/checkout", {"plan": "pro"}), ("/billing/portal", None)):
        r = client.post(path, json=payload, headers=org["h"])
        assert r.status_code == 501 and code(r) == "billing_not_enabled"


def test_get_billing_in_stripe_mode_shows_status(client, org, stripe_mode):
    link_stripe(client, org["id"])
    deliver(client, event("customer.subscription.created", sub(org["id"], "trialing", ("price_pro",))))
    body = client.get("/billing", headers=org["h"]).json()
    assert body["can_manage"] is True and body["subscription_status"] == "trialing" and body["contact"] is None
    assert body["purchasable_plans"] == ["enterprise", "pro", "starter"]
    assert client.get("/billing", headers=org["dev_h"]).json()["can_manage"] is False


def test_secret_key_fetch_applies_stripe_state_and_sync(client, org, session_factory, stripe_mode, monkeypatch):
    import stripe

    monkeypatch.setattr(settings, "STRIPE_SECRET_KEY", "sk_test_dummy_not_live")
    state = {"sub": sub(org["id"], "canceled", ("price_pro",)), "fail": False}

    def _retrieve(sub_id, api_key=None):
        assert api_key == "sk_test_dummy_not_live"
        if state["fail"]:
            raise RuntimeError("stripe down")
        return state["sub"]
    monkeypatch.setattr(stripe.Subscription, "retrieve", _retrieve)
    link_stripe(client, org["id"])  # checkout fetches: canceled → stays starter
    # the event says active/pro but Stripe now says canceled: Stripe's state wins
    state["sub"] = sub(org["id"], "canceled", ("price_ent",))
    deliver(client, event("customer.subscription.updated", sub(org["id"], "active", ("price_pro",))))
    assert get_org(session_factory, org["id"]).plan == "starter"
    # fetch failure → falls back to the event object
    state["fail"] = True
    deliver(client, event("customer.subscription.updated", sub(org["id"], "active", ("price_pro",))))
    assert get_org(session_factory, org["id"]).plan == "pro"
    # platform sync applies the fetched state (audited)
    state.update(fail=False, sub=sub(org["id"], "active", ("price_ent",)))
    ph = platform_headers(client)
    r = client.post(f"/platform-admin/api/companies/{org['id']}/billing/sync", json={"reason": "check (doc 20)"}, headers=ph)
    assert r.status_code == 200 and r.json()["changed"] is True
    assert get_org(session_factory, org["id"]).plan == "enterprise"
    assert count(session_factory, PlatformAuditLogORM, PlatformAuditLogORM.action == "company.billing_synced") == 1
    # daily reconciliation: no mismatch now, then one after Stripe changes
    from app.services import stripe_webhook as sw

    async def _reconcile():
        async with session_factory() as db:
            return await sw.reconcile_with_stripe(db)
    assert run(_reconcile()) == {"checked": 1, "mismatches": 0, "failed": 0}
    state["sub"] = sub(org["id"], "active", ("price_pro",))
    assert run(_reconcile())["mismatches"] == 1
    assert get_org(session_factory, org["id"]).plan == "pro"


def test_sync_requires_stripe_mode_and_a_link(client, org, stripe_mode, monkeypatch):
    ph = platform_headers(client)
    url = f"/platform-admin/api/companies/{org['id']}/billing/sync"
    r = client.post(url, json={"reason": "check (doc 20)"}, headers=ph)
    assert r.status_code == 409 and code(r) == "billing_not_linked"
    monkeypatch.setattr(settings, "BILLING_MODE", "manual")
    r = client.post(url, json={"reason": "check (doc 20)"}, headers=ph)
    assert r.status_code == 501


def test_stripe_event_retention(client, org, session_factory, stripe_mode):
    from app.services import stripe_webhook as sw

    deliver(client, event("customer.created", {"id": "cus_9"}))
    sql(session_factory, "UPDATE stripe_events SET received_at = :old", old=datetime.utcnow() - timedelta(days=91))
    deliver(client, event("customer.created", {"id": "cus_10"}))

    async def _purge():
        async with session_factory() as db:
            return await sw.purge_old_events(db)
    assert run(_purge()) == 1 and count(session_factory, StripeEventORM) == 1


# ── Strict monthly API quota ─────────────────────────────────────────────────

def test_api_quota_is_strict_and_not_double_counted(client, org, session_factory):
    cap(client, org, monthly_api_request_limit=3)
    live = api_key(client, org)
    for _ in range(3):
        assert client.get("/v1/tickets/TKT-NOPE", headers=K(live)).status_code == 404
    r = client.get("/v1/tickets/TKT-NOPE", headers=K(live))
    assert r.status_code == 429 and code(r) == "monthly_quota_exceeded" and int(r.headers["Retry-After"]) > 0
    assert record(session_factory, org["id"]).api_requests == 3
    billable = count(session_factory, ApiRequestLogORM, ApiRequestLogORM.organization_id == org["id"],
                     ApiRequestLogORM.billable.is_(True))
    assert billable == 3  # the counter equals the billable log rows: no second bump at log time

    async def _reconcile():
        async with session_factory() as db:
            return await usage_service.reconcile_usage(db, org["id"], up.current_period(), reason="test")
    assert run(_reconcile())["differences"] == {}


def test_non_billable_requests_release_their_reservation(client, org, session_factory, monkeypatch):
    cap(client, org, monthly_api_request_limit=2)
    live = api_key(client, org)

    async def _boom(*a, **kw):
        raise RuntimeError("boom")
    monkeypatch.setattr("app.services.customer_service.list_customers", _boom)
    assert client.get("/v1/customers", headers=K(live)).status_code == 500
    assert record(session_factory, org["id"]).api_requests == 0  # released
    monkeypatch.undo()
    monkeypatch.setattr(settings, "REDIS_URL", None)
    assert client.get("/v1/tickets/TKT-NOPE", headers=K(live)).status_code == 404
    assert client.get("/v1/tickets/TKT-NOPE", headers=K(live)).status_code == 404
    assert client.get("/v1/tickets/TKT-NOPE", headers=K(live)).status_code == 429
    assert record(session_factory, org["id"]).api_requests == 2


def test_api_quota_alerts_fire_once(client, org, session_factory):
    cap(client, org, monthly_api_request_limit=5)
    live = api_key(client, org)
    for _ in range(6):
        client.get("/v1/tickets/TKT-NOPE", headers=K(live))
    rows = run(_alerts(session_factory, org["id"], "api_requests"))
    assert sorted(a.threshold for a in rows) == ["100", "80"]


async def _alerts(session_factory, org_id, metric):
    async with session_factory() as db:
        return (await db.execute(select(UsageAlertORM).where(UsageAlertORM.organization_id == org_id,
                                                             UsageAlertORM.metric == metric))).scalars().all()


def test_test_keys_and_unlimited_orgs_are_unchanged(client, org, session_factory):
    cap(client, org, monthly_api_request_limit=1)
    test = api_key(client, org, env="test")
    for _ in range(3):
        assert client.get("/v1/tickets/TKT-NOPE", headers=K(test)).status_code == 404
    assert record(session_factory, org["id"]) is None or record(session_factory, org["id"]).api_requests == 0
    cap(client, org, monthly_api_request_limit=None)
    live = api_key(client, org)
    for _ in range(3):
        assert client.get("/v1/tickets/TKT-NOPE", headers=K(live)).status_code == 404
    assert record(session_factory, org["id"]).api_requests == 3  # counted at log time, as before


# ── Knowledge documents ──────────────────────────────────────────────────────

def upload(client, org, name, env="production"):
    return client.post(f"/knowledge/documents/upload?environment={env}",
                       files={"file": (name, f"content of {name}".encode(), "text/plain")}, headers=org["h"])


def test_document_limit_counts_both_environments_and_not_versions(client, org, session_factory):
    cap(client, org, max_knowledge_docs=2)
    first = upload(client, org, "a.txt")
    assert first.status_code == 201, first.text
    assert upload(client, org, "b.txt", env="test").status_code == 201
    r = upload(client, org, "c.txt")
    assert r.status_code == 402 and r.json()["detail"]["code"] == "knowledge_doc_limit_exceeded"
    # a new version of an existing document is not a new document
    r = client.post(f"/knowledge/documents/{first.json()['id']}/versions",
                    files={"file": ("a2.txt", b"replacement content", "text/plain")}, headers=org["h"])
    assert r.status_code == 202, r.text
    assert limits_items(client, org)["knowledge_docs"]["used"] == 2


def test_upload_rechecks_the_limit_under_the_lock(client, org, monkeypatch):
    """The early check passes, a concurrent upload lands, the locked re-count refuses."""
    cap(client, org, max_knowledge_docs=1)
    from app.api import knowledge as kapi

    real = kapi.check_knowledge_doc_limit
    calls = {"n": 0}

    async def _check(db, org_id):
        calls["n"] += 1
        if calls["n"] == 1:
            return None  # the unlocked early check saw room
        return await real(db, org_id)
    assert upload(client, org, "a.txt").status_code == 201
    monkeypatch.setattr(kapi, "check_knowledge_doc_limit", _check)
    r = upload(client, org, "b.txt")
    assert r.status_code == 402 and calls["n"] == 2


# ── AI runs ──────────────────────────────────────────────────────────────────

@pytest.fixture()
def graph(monkeypatch):
    from app.models.ai import AIRunORM
    from app.services import ai_service

    class Graph:
        fail = False
        runs = 0

        async def ainvoke(self, state):
            self.runs += 1
            db = state["db"]
            r = await db.get(AIRunORM, state["ai_run_id"])
            r.prompt_tokens, r.completion_tokens = 1000, 500
            if self.fail:
                raise RuntimeError("model error")
            r.status = "completed"
            await db.commit()

    g = Graph()
    monkeypatch.setattr(ai_service, "agent_graph", g)
    return g


def test_ai_run_limit_is_enforced(client, org, session_factory, graph):
    cap(client, org, monthly_ai_run_limit=1)
    t = client.post("/tickets", json={"title": "Help", "message": "Broken"}, headers=org["h"]).json()
    r = client.post(f"/ai/tickets/{t['id']}/run", headers=org["h"])
    assert r.status_code == 200 and r.json()["status"] == "completed", r.text
    r = client.post(f"/ai/tickets/{t['id']}/run", headers=org["h"])
    assert r.status_code == 402 and code(r) == "ai_run_limit_exceeded"
    assert graph.runs == 1 and record(session_factory, org["id"]).ai_runs_executed == 1  # counted once

    async def _reconcile():
        async with session_factory() as db:
            return await usage_service.reconcile_usage(db, org["id"], up.current_period(), reason="test")
    assert run(_reconcile())["differences"] == {}


def test_failed_ai_run_releases_its_reservation(client, org, session_factory, graph):
    cap(client, org, monthly_ai_run_limit=1)
    t = client.post("/tickets", json={"title": "Help", "message": "Broken"}, headers=org["h"]).json()
    graph.fail = True
    assert client.post(f"/ai/tickets/{t['id']}/run", headers=org["h"]).json()["status"] == "failed"
    assert record(session_factory, org["id"]).ai_runs_executed == 0
    graph.fail = False
    assert client.post(f"/ai/tickets/{t['id']}/run", headers=org["h"]).json()["status"] == "completed"
    assert record(session_factory, org["id"]).ai_runs_executed == 1


def test_automatic_ai_is_skipped_on_inbound_tickets_with_an_event(client, org, session_factory, graph):
    from app.models.ticket import TicketEventORM

    cap(client, org, monthly_ai_run_limit=1)
    set_usage(session_factory, org["id"], ai_runs_executed=1)
    wkey = client.post("/settings/widget", json={"name": "Site"}, headers=org["h"]).json()["key"]
    r = client.post("/widget/tickets", json={"name": "V", "email": "v@x.io", "message": "hi"},
                    headers={"X-Widget-Key": wkey})
    assert r.status_code == 201, r.text  # the ticket is still created
    assert graph.runs == 0
    assert count(session_factory, TicketEventORM, TicketEventORM.ticket_id == r.json()["ticket_id"],
                 TicketEventORM.event_type == "ai_skipped") == 1


def test_ai_run_limit_overrides_and_caps_apply(client, org):
    ph = platform_headers(client)
    client.post(f"/platform-admin/api/companies/{org['id']}/limits",
                json={"limits": {"monthly_ai_run_limit": 50}, "reason": "trial boost"}, headers=ph)
    assert limits_items(client, org)["ai_runs"]["limit"] == 50
    r = client.patch("/settings/plan", json={"monthly_ai_run_limit": 60}, headers=org["h"])
    assert r.status_code == 422 and code(r) == "limit_above_entitlement"
    cap(client, org, monthly_ai_run_limit=20)
    item = limits_items(client, org)["ai_runs"]
    assert (item["limit"], item["entitlement"], item["cap"]) == (20, 50, 20)
    assert billing_service.PLAN_LIMITS["starter"]["monthly_ai_run_limit"] == 1000
    assert billing_service.PLAN_LIMITS["enterprise"]["monthly_ai_run_limit"] is None
    assert billing_service.PLAN_LIMITS["business"]["monthly_ai_run_limit"] == 20000


def test_ai_cost_alert_fires_once_and_is_platform_only(client, org, session_factory, monkeypatch, notices):
    monkeypatch.setattr(settings, "AI_COST_ALERT_USD", 0.000001)

    async def _record(run_id):
        async with session_factory() as db:
            await usage_service.ensure_seed_prices(db)
            await usage_service.record_ai_run(db, organization_id=org["id"], ai_run_id=run_id,
                                              model="gemini-1.5-flash", prompt_tokens=10_000, completion_tokens=5_000)
            await db.commit()
    run(_record("AIR-1"))
    run(_record("AIR-2"))
    assert len(run(_alerts(session_factory, org["id"], "ai_cost"))) == 1
    assert notices == []  # never shown to the company
    page = client.get("/platform-admin/api/alerts/ai-cost", headers=platform_headers(client)).json()
    assert [i["company_id"] for i in page["items"]] == [org["id"]]


# ── Over-limit behaviour ─────────────────────────────────────────────────────

def test_ticket_alerts_fire_once_per_period(client, org, session_factory, notices):
    cap(client, org, monthly_ticket_limit=5)
    for i in range(5):
        assert client.post("/tickets", json={"title": f"T{i}", "message": "m"}, headers=org["h"]).status_code == 201
    r = client.post("/tickets", json={"title": "T6", "message": "m"}, headers=org["h"])
    assert r.status_code == 402
    rows = run(_alerts(session_factory, org["id"], "tickets"))
    assert sorted(a.threshold for a in rows) == ["100", "80"]
    types = [n.type for n in run(_notifications(session_factory, org["id"]))]
    assert types.count("usage.tickets.80") == 1 and types.count("usage.tickets.100") == 1  # owner only admin here
    assert sum(1 for n in notices if "80%" in n["subject"]) == 1
    # evaluation again (e.g. a cap change) doesn't fire twice
    cap(client, org, monthly_ticket_limit=5)
    assert len(run(_alerts(session_factory, org["id"], "tickets"))) == 2


def test_nothing_is_deleted_and_existing_resources_keep_working(client, org, session_factory):
    ph = platform_headers(client)
    assert upload(client, org, "a.txt").status_code == 201
    assert upload(client, org, "b.txt").status_code == 201
    t = client.post("/tickets", json={"title": "Help", "message": "Broken"}, headers=org["h"]).json()
    client.post(f"/platform-admin/api/companies/{org['id']}/limits",
                json={"limits": {"max_knowledge_docs": 1, "monthly_ticket_limit": 1, "max_members": 1},
                      "reason": "downgrade test"}, headers=ph)
    docs = client.get("/knowledge/documents", headers=org["h"]).json()
    assert len(docs["items"] if isinstance(docs, dict) else docs) == 2  # nothing deleted
    assert client.get(f"/tickets/{t['id']}", headers=org["h"]).status_code == 200
    assert client.post(f"/tickets/{t['id']}/messages", json={"body": "still works"},
                       headers=org["h"]).status_code in (200, 201)
    assert client.get("/tickets", headers=org["dev_h"]).status_code == 200  # members keep access
    assert upload(client, org, "c.txt").status_code == 402  # only NEW usage is blocked
    assert client.post("/tickets", json={"title": "x", "message": "y"}, headers=org["h"]).status_code == 402
    r = client.post("/invitations", json={"email": "new@acme.example.com", "role": "viewer"}, headers=org["h"])
    assert r.status_code == 409 and code(r) == "seat_limit_reached"


@pytest.fixture()
def integration(org, session_factory):
    async def _create():
        async with session_factory() as db:
            from app.services.email_service import store_integration
            return await store_integration(db, org["id"], "gmail", "support@acme.example.com",
                                           {"access_token": "a", "refresh_token": "r", "expires_in": 36000})
    return run(_create())


def ingest(session_factory, integration, msg_id, subject="Hello"):
    from app.services import email_service

    async def _go():
        async with session_factory() as db:
            integ = await db.get(type(integration), integration.id)
            return await email_service.ingest_inbound_email(
                db, integ, provider="email_gmail", message_id=msg_id, thread_id=f"th-{msg_id}",
                from_email="carol@x.io", from_name="Carol", subject=subject, body="Body",
            )
    return run(_go())


def test_inbound_soft_overage_then_friendly_widget_error_and_blocked_emails(
        client, org, integration, session_factory, monkeypatch):
    from app.models.email import EmailMessageORM

    async def _noop(db, ticket_id, **_kw):
        return {}
    monkeypatch.setattr("app.services.widget_service.run_ai_on_ticket", _noop)
    cap(client, org, monthly_ticket_limit=10)  # soft limit for customer channels: 11
    for i in range(10):
        assert client.post("/tickets", json={"title": f"T{i}", "message": "m"}, headers=org["h"]).status_code == 201
    assert client.post("/tickets", json={"title": "x", "message": "m"}, headers=org["h"]).status_code == 402  # portal: hard
    wkey = client.post("/settings/widget", json={"name": "Site"}, headers=org["h"]).json()["key"]
    r = client.post("/widget/tickets", json={"name": "V", "email": "v@x.io", "message": "hi"},
                    headers={"X-Widget-Key": wkey})
    assert r.status_code == 201  # inside the 10 % overage
    assert [a.threshold for a in run(_alerts(session_factory, org["id"], "tickets"))].count("soft_overage") == 1
    r = client.post("/widget/tickets", json={"name": "V", "email": "v@x.io", "message": "again"},
                    headers={"X-Widget-Key": wkey})
    assert r.status_code == 503 and code(r) == "support_unavailable"
    assert "plan" not in r.json()["detail"]["message"].lower() and "limit" not in r.json()["detail"]["message"].lower()
    assert ingest(session_factory, integration, "m1") is False
    blocked = count(session_factory, EmailMessageORM, EmailMessageORM.quota_blocked.is_(True))
    assert blocked == 1
    assert client.get("/usage/limits", headers=org["h"]).json()["blocked_emails"] == 1
    assert record(session_factory, org["id"]).tickets_created == 11


def test_blocked_emails_become_tickets_oldest_first_when_quota_frees(client, org, integration, session_factory):
    from app.models.email import EmailMessageORM
    from app.models.ticket import TicketORM
    from app.services import email_service

    cap(client, org, monthly_ticket_limit=1)  # soft limit 2
    set_usage(session_factory, org["id"], tickets_created=2)
    for i, subject in enumerate(("first", "second", "third")):
        assert ingest(session_factory, integration, f"b{i}", subject=subject) is False
        sql(session_factory, "UPDATE email_messages SET created_at = :at WHERE provider_message_id = :m",
            at=datetime.utcnow() - timedelta(minutes=10 - i), m=f"b{i}")

    async def _release():
        async with session_factory() as db:
            return await email_service.release_quota_blocked_emails(db)
    assert run(_release()) == {"released": 0, "still_blocked": 3}
    cap(client, org, monthly_ticket_limit=2)  # soft limit 3 → one more ticket
    assert run(_release()) == {"released": 1, "still_blocked": 2}
    titles = [t.title for t in run(_tickets(session_factory, org["id"]))]
    assert titles == ["first"]
    cap(client, org, monthly_ticket_limit=None)
    assert run(_release())["released"] == 2
    assert [t.title for t in run(_tickets(session_factory, org["id"]))] == ["first", "second", "third"]
    assert count(session_factory, EmailMessageORM, EmailMessageORM.quota_blocked.is_(True)) == 0
    assert count(session_factory, EmailMessageORM, EmailMessageORM.ticket_id.is_(None)) == 0
    assert TicketORM  # imported for the helper


async def _tickets(session_factory, org_id):
    from app.models.ticket import TicketORM
    async with session_factory() as db:
        return (await db.execute(select(TicketORM).where(TicketORM.organization_id == org_id)
                                 .order_by(TicketORM.created_at, TicketORM.id))).scalars().all()


def test_usage_page_shows_every_limit_with_entitlement_cap_and_state(client, org, session_factory):
    cap(client, org, monthly_ticket_limit=10)
    set_usage(session_factory, org["id"], tickets_created=9)
    items = limits_items(client, org)
    assert set(items) == {"tickets", "api_requests", "ai_runs", "api_rate_limit", "knowledge_docs", "seats"}
    t = items["tickets"]
    assert (t["used"], t["limit"], t["entitlement"], t["cap"], t["state"]) == (9, 10, 500, 10, "warning")
    assert t["inbound_soft_limit"] == 11
    assert items["seats"]["used"] == 2 and items["seats"]["limit"] == 5
    assert items["ai_runs"]["limit"] == 1000 and items["ai_runs"]["state"] == "ok"


# ── Rate limiter in production ───────────────────────────────────────────────

def test_production_without_redis_refuses_to_start(monkeypatch):
    from app import main

    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    monkeypatch.setattr(settings, "JWT_SECRET", "a-real-production-secret-of-length-40!!")
    monkeypatch.setattr(settings, "PLATFORM_ADMIN_SECRET", "another-real-production-secret-40chars!")
    monkeypatch.setattr(settings, "QDRANT_URL", "http://qdrant:6333")
    monkeypatch.setattr(settings, "REDIS_URL", None)
    monkeypatch.setattr(settings, "PLATFORM_ADMIN_BOOTSTRAP", "")  # doc 20: must be empty in production
    with pytest.raises(RuntimeError) as exc:
        main._assert_production_secrets()
    assert "REDIS_URL" in str(exc.value)
    monkeypatch.setattr(settings, "REDIS_URL", "redis://redis:6379/0")
    main._assert_production_secrets()


def test_fallback_divides_limits_and_marks_readiness_degraded(client, monkeypatch):
    from app.core import api_key_rate_limit as rl

    monkeypatch.setattr(settings, "WEB_CONCURRENCY", 4)
    limiter = rl.ApiKeyRateLimiter("redis://127.0.0.1:1/0")
    limiter._redis_failed(ConnectionError("refused"))
    assert limiter.fallback_active()

    async def _check():
        out = []
        for _ in range(3):
            d = await limiter.check(organization_id="ORG-1", environment="production", key_id="K1",
                                    org_limit=8, key_limit=100)
            out.append(d.allowed)
        return out
    assert run(_check()) == [True, True, False]  # 8 // 4 workers = 2 per process
    monkeypatch.setattr(rl, "_limiter", limiter)
    body = client.get("/health/ready").json()
    assert body["status"] == "degraded" and body["checks"]["rate_limiter"].startswith("fallback_in_memory")


# ── Separation of company and platform ───────────────────────────────────────

def test_company_routes_cannot_change_plan_source_or_entitlements(client, org, session_factory):
    r = client.patch("/settings/plan", json={"plan": "enterprise", "billing_source": "stripe"}, headers=org["h"])
    assert r.status_code == 200
    o = get_org(session_factory, org["id"])
    assert o.plan == "starter" and o.billing_source == "manual"
    r = client.patch("/settings/plan", json={"monthly_ticket_limit": 999_999}, headers=org["h"])
    assert r.status_code == 422 and code(r) == "limit_above_entitlement"
    for path, body in ((f"/platform-admin/api/companies/{org['id']}/plan", {"plan": "pro", "reason": "self serve"}),
                       (f"/platform-admin/api/companies/{org['id']}/limits", {"limits": {"max_members": 99}, "reason": "more seats"}),
                       (f"/platform-admin/api/companies/{org['id']}/billing/source",
                        {"billing_source": "stripe", "reason": "switch (doc 20)"})):
        assert client.post(path, json=body, headers=org["h"]).status_code == 401
    assert get_org(session_factory, org["id"]).plan == "starter"


def test_counting_rules_are_published_with_the_limits(client, org):
    rules = client.get("/usage/limits", headers=org["h"]).json()["counting_rules"]
    metrics = {r["metric"] for r in rules}
    assert {"tickets", "api_requests", "ai_runs", "knowledge_docs", "seats", "over_limit"} <= metrics
    assert all(r["rule"] for r in rules)


def test_soft_limit_arithmetic():
    assert bp.soft_limit(0) == 0  # zero means no tickets, from any channel
    assert bp.soft_limit(1) == 2 and bp.soft_limit(10) == 11 and bp.soft_limit(500) == 550
    assert bp.threshold_count(10, 80) == 8 and bp.threshold_count(7, 80) == 6
