"""Stripe webhook endpoint (doc 19). Processing rules live in ``app/services/stripe_webhook.py``.

Manual billing mode → 501 ``billing_not_enabled``. Bad signature → 400. Duplicate, stale,
ignored and permanently failed events → 200 with their status. Temporary errors → 500 (Stripe
retries).
"""
from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.billing_policy import BillingRuleError
from app.db.database import get_db
from app.services import stripe_webhook as sw

router = APIRouter(prefix="/stripe", tags=["stripe"])


@router.post("/webhook")
async def stripe_webhook(request: Request, db: AsyncSession = Depends(get_db)):
    if not sw.stripe_enabled():
        raise BillingRuleError("billing_not_enabled", 501)
    payload = await request.body()
    return await sw.handle_webhook(db, payload, request.headers.get("stripe-signature"))
