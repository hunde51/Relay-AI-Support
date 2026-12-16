"""Company billing (doc 19).

``GET /billing``: any member (the grace banner is shown to everyone). Checkout and Customer
Portal: company owner only (``BILLING_MANAGE``), Stripe mode only. In manual mode plans are
assigned by the platform; ``GET /billing`` returns the contact information instead.
RelayAI builds no invoice or payment screens: Stripe's hosted pages handle them.
"""
from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import require_permission, require_portal_user
from app.core.billing_policy import BillingRuleError
from app.core.config import settings
from app.core.rbac import Permission
from app.db.database import get_db
from app.models.org import OrganizationORM
from app.services import billing_service
from app.services import stripe_webhook as sw
from app.services.audit_service import record_audit
from app.services.organization_service import accepts_new_members

router = APIRouter(prefix="/billing", tags=["billing"])

LIVE_SUBSCRIPTION = ("trialing", "active", "past_due", "incomplete")


class CheckoutRequest(BaseModel):
    plan: str


async def _org(db: AsyncSession, current_user: dict) -> OrganizationORM:
    org = await db.get(OrganizationORM, current_user["organization_id"])
    if org is None:
        raise BillingRuleError("organization_unavailable", 403)
    return org


@router.get("")
async def get_billing(
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_portal_user),
):
    org = await _org(db, current_user)
    stripe_mode = sw.stripe_enabled()
    purchasable = sorted({plan for plan in sw.price_map().values()}) if stripe_mode else []
    return {
        **billing_service.billing_state(org),
        "can_manage": bool(current_user.get("is_owner")) and stripe_mode,
        "purchasable_plans": purchasable,
        "contact": None if stripe_mode else {
            "email": settings.BILLING_CONTACT_EMAIL or None,
            "url": f"{settings.FRONTEND_URL.rstrip('/')}/contact",
            "message": "Plans are assigned by RelayAI. Contact us to change your plan.",
        },
        "limits": await billing_service.get_limit_breakdown(db, org.id),
    }


@router.post("/checkout")
async def start_checkout(
    body: CheckoutRequest,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_permission(Permission.BILLING_MANAGE)),
):
    if not sw.stripe_enabled():
        raise BillingRuleError("billing_not_enabled", 501)
    org = await _org(db, current_user)
    if not accepts_new_members(org):
        raise BillingRuleError("organization_unavailable", 403)
    if body.plan not in billing_service.ASSIGNABLE_PLANS:
        raise BillingRuleError("plan_not_available", 422)
    if org.billing_source == "stripe" and org.subscription_status in LIVE_SUBSCRIPTION:
        raise BillingRuleError("use_billing_portal", 409)
    url = sw.create_checkout_session(org, body.plan)
    record_audit(db, organization_id=org.id, actor_user_id=current_user.get("user_id"),
                 action="billing.checkout_started", resource_type="organization", resource_id=org.id,
                 metadata={"plan": body.plan})
    await db.commit()
    return {"url": url}


@router.post("/portal")
async def open_portal(
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_permission(Permission.BILLING_MANAGE)),
):
    if not sw.stripe_enabled():
        raise BillingRuleError("billing_not_enabled", 501)
    org = await _org(db, current_user)
    return {"url": sw.create_portal_session(org)}
