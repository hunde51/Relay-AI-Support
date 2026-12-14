"""Portal customers (doc 15).

Reads: every member. Create / update / archive: ``customers:write`` (admin,
developer). Merge / erase: ``customers:admin`` (admin). All rules live in
``customer_service`` and ``app/core/customer_policy.py``.
"""
from typing import Literal, Optional

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import require_permission, require_portal_user
from app.core import customer_policy as cp
from app.core.rbac import Permission
from app.db.database import get_db
from app.schemas.customer import CustomerCreate, CustomerMerge, CustomerUpdate
from app.services import customer_service as cs

router = APIRouter(prefix="/customers", tags=["customers"])

StatusFilter = Literal["active", "archived", "merged", "erased", "all"]
Sort = Literal["created_at_desc", "created_at_asc", "name_asc"]
Env = Literal["test", "production"]


@router.get("")
async def list_customers(
    search: Optional[str] = Query(None, max_length=cp.SEARCH_MAX),
    status: StatusFilter = Query("active"),
    environment: Env = Query("production"),
    sort: Sort = Query("created_at_desc"),
    page: int = Query(1, ge=1),
    page_size: int = Query(cp.PAGE_SIZE_DEFAULT, ge=1, le=cp.PAGE_SIZE_MAX),
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_portal_user),
):
    """Paginated ``{items, total, page, page_size, pages}`` (same shape as ``/tickets``)."""
    return await cs.list_customers(
        db, current_user["organization_id"], environment=environment, status=status,
        search=search, sort=sort, page=page, page_size=page_size,
    )


@router.post("", status_code=201)
async def create_customer(
    data: CustomerCreate,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_permission(Permission.CUSTOMERS_WRITE)),
):
    customer = await cs.create_customer(
        db, organization_id=current_user["organization_id"], environment=data.environment,
        email=data.email, name=data.name, external_id=data.external_id, company=data.company,
        metadata=data.metadata, actor_user_id=current_user.get("user_id"),
    )
    return await cs.customer_dict(db, customer)


@router.get("/{customer_id}")
async def get_customer(
    customer_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_portal_user),
):
    """Any status: a merged id answers 200 with ``status: merged`` and ``merged_into_id``."""
    customer = await cs.get_customer(db, current_user["organization_id"], customer_id)
    return await cs.customer_dict(db, customer)


@router.patch("/{customer_id}")
async def update_customer(
    customer_id: str,
    data: CustomerUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_permission(Permission.CUSTOMERS_WRITE)),
):
    customer = await cs.update_customer(
        db, current_user["organization_id"], customer_id, data.changes(),
        actor_user_id=current_user.get("user_id"),
    )
    return await cs.customer_dict(db, customer)


@router.post("/{customer_id}/merge")
async def merge_customer(
    customer_id: str,
    data: CustomerMerge,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_permission(Permission.CUSTOMERS_ADMIN)),
):
    """Merge ``source_customer_id`` into this customer. Repeating it returns 200 again."""
    target, summary = await cs.merge_customers(
        db, current_user["organization_id"], customer_id, data.source_customer_id,
        actor_user_id=current_user.get("user_id"),
    )
    return {**await cs.customer_dict(db, target), "merge": summary}


@router.post("/{customer_id}/archive")
async def archive_customer(
    customer_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_permission(Permission.CUSTOMERS_WRITE)),
):
    customer = await cs.set_archived(db, current_user["organization_id"], customer_id, True,
                                     actor_user_id=current_user.get("user_id"))
    return await cs.customer_dict(db, customer)


@router.post("/{customer_id}/unarchive")
async def unarchive_customer(
    customer_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_permission(Permission.CUSTOMERS_WRITE)),
):
    customer = await cs.set_archived(db, current_user["organization_id"], customer_id, False,
                                     actor_user_id=current_user.get("user_id"))
    return await cs.customer_dict(db, customer)


@router.delete("/{customer_id}", status_code=204)
async def erase_customer(
    customer_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_permission(Permission.CUSTOMERS_ADMIN)),
):
    """Erase personal data (tickets and messages are kept). Repeat → 204."""
    await cs.erase_customer(db, current_user["organization_id"], customer_id,
                            actor_user_id=current_user.get("user_id"))
    return Response(status_code=204)


@router.get("/{customer_id}/tickets")
async def get_customer_tickets(
    customer_id: str,
    page: int = Query(1, ge=1),
    page_size: int = Query(cp.PAGE_SIZE_DEFAULT, ge=1, le=cp.PAGE_SIZE_MAX),
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_portal_user),
):
    return await cs.list_customer_tickets(db, current_user["organization_id"], customer_id,
                                          page=page, page_size=page_size)


@router.get("/{customer_id}/timeline")
async def get_customer_timeline(
    customer_id: str,
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=cp.PAGE_SIZE_MAX),
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_portal_user),
):
    return await cs.customer_timeline(db, current_user["organization_id"], customer_id,
                                      page=page, page_size=page_size)
