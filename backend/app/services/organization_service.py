"""Organization naming, slugs, closure requests and the last-admin invariant."""
from __future__ import annotations

import re
import secrets
import unicodedata

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.identity import IdentityValidationError, check_display_name
from app.core.rbac import CompanyRole
from app.models.org import OrganizationORM, UserORM

ORG_NAME_MAX_LENGTH = 100
SLUG_MAX_BASE_LENGTH = 48
SLUG_FALLBACK = "org"
# Sequential suffixes are tried first (company, company-2, ...); after this
# many collisions in a row (heavy concurrency) a random suffix guarantees
# progress.
SLUG_SEQUENTIAL_ATTEMPTS = 5
SLUG_MAX_ATTEMPTS = 8


# Company names appear in emails RelayAI sends to outsiders (invitations), so a
# company may not pass itself off as RelayAI ("RelayAI Security", "Relay-AI").
RESERVED_NAME_FRAGMENTS = ("relayai",)


def normalize_org_name(raw: str | None) -> str:
    """NFKC, trim, collapse internal whitespace. Required, ≤ 100 safe characters."""
    name = " ".join(unicodedata.normalize("NFKC", raw or "").split())
    if not name:
        raise IdentityValidationError("invalid_organization_name", "Organization name is required.")
    if len(name) > ORG_NAME_MAX_LENGTH:
        raise IdentityValidationError(
            "invalid_organization_name",
            f"Organization name must be at most {ORG_NAME_MAX_LENGTH} characters.",
        )
    check_display_name(name, "invalid_organization_name", "Organization name")
    squashed = re.sub(r"[^a-z0-9]", "", slug_base(name))
    if any(fragment in squashed for fragment in RESERVED_NAME_FRAGMENTS):
        raise IdentityValidationError(
            "invalid_organization_name", "Organization name can't include RelayAI."
        )
    return name


def slug_base(name: str) -> str:
    """ASCII, lowercase, hyphen-separated; never empty."""
    ascii_name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_name.lower()).strip("-")
    slug = slug[:SLUG_MAX_BASE_LENGTH].strip("-")
    return slug or SLUG_FALLBACK


async def next_available_slug(db: AsyncSession, base: str, attempt: int = 0) -> str:
    """Return ``base`` or ``base-N`` with the smallest free N ≥ 2.

    This is only a best guess: the unique index on organizations.slug is the
    authority, and callers retry on IntegrityError (see ``signup``).
    """
    if attempt >= SLUG_SEQUENTIAL_ATTEMPTS:
        return f"{base}-{secrets.token_hex(3)}"
    rows = await db.execute(
        select(OrganizationORM.slug).where(
            (OrganizationORM.slug == base) | OrganizationORM.slug.like(f"{base}-%")
        )
    )
    pattern = re.compile(rf"^{re.escape(base)}(?:-(\d+))?$")
    taken: set[int] = set()
    for (slug,) in rows:
        m = pattern.match(slug)
        if m:
            taken.add(int(m.group(1)) if m.group(1) else 1)
    if 1 not in taken:
        return base
    n = 2
    while n in taken:
        n += 1
    return f"{base}-{n}"


# ── Last-admin invariant ─────────────────────────────────────────────────────

async def lock_organization(db: AsyncSession, organization_id: str) -> OrganizationORM | None:
    """Row-lock the organization (PostgreSQL ``FOR UPDATE``).

    Every membership change that can reduce the number of active admins takes
    this lock first, so two admins demoting each other at the same moment are
    serialised and cannot leave the organization without an admin. SQLite
    ignores FOR UPDATE but serialises writers anyway.
    """
    result = await db.execute(
        select(OrganizationORM).where(OrganizationORM.id == organization_id).with_for_update()
    )
    return result.scalar_one_or_none()


async def count_active_admins(db: AsyncSession, organization_id: str) -> int:
    result = await db.execute(
        select(func.count()).select_from(UserORM).where(
            UserORM.organization_id == organization_id,
            UserORM.role == CompanyRole.ADMIN.value,
            UserORM.is_active == True,  # noqa: E712
            UserORM.removed_at.is_(None),
        )
    )
    return int(result.scalar_one())


# ── Closure requests ─────────────────────────────────────────────────────────

class OrganizationError(Exception):
    def __init__(self, code: str, message: str, status_code: int = 409):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


async def request_closure(
    db: AsyncSession, *, organization_id: str, actor_user_id: str, confirmation: str, reason: str | None,
) -> OrganizationORM:
    """Record the company owner's request to close the organization. COMMITS.

    Requires typing the organization's slug as confirmation. Nothing is
    suspended or deleted: final closure / deletion is a platform-admin
    decision under the retention policy (see doc 11 §decisions).
    """
    from app.models.base import utc_now
    from app.services.audit_service import record_audit

    org = await lock_organization(db, organization_id)
    if not org:
        raise OrganizationError("organization_not_found", "Organization not found", 404)
    if (confirmation or "").strip() != org.slug:
        await db.rollback()
        raise OrganizationError(
            "confirmation_mismatch",
            "Type the organization's address (slug) exactly to confirm the closure request.",
            422,
        )
    if org.closure_requested_at is not None:
        await db.rollback()
        raise OrganizationError("closure_already_requested", "Closure has already been requested.")
    org.closure_requested_at = utc_now()
    org.closure_requested_by_user_id = actor_user_id
    org.closure_reason = (reason or "").strip()[:500] or None
    record_audit(db, organization_id=organization_id, actor_user_id=actor_user_id,
                 action="organization.closure_requested", resource_type="organization",
                 resource_id=organization_id, metadata={"reason": org.closure_reason})
    await db.commit()
    return org


async def cancel_closure(db: AsyncSession, *, organization_id: str, actor_user_id: str) -> OrganizationORM:
    from app.services.audit_service import record_audit

    org = await lock_organization(db, organization_id)
    if not org:
        raise OrganizationError("organization_not_found", "Organization not found", 404)
    if org.closure_requested_at is None:
        await db.rollback()
        raise OrganizationError("closure_not_requested", "No closure request is pending.", 404)
    org.closure_requested_at = None
    org.closure_requested_by_user_id = None
    org.closure_reason = None
    record_audit(db, organization_id=organization_id, actor_user_id=actor_user_id,
                 action="organization.closure_cancelled", resource_type="organization",
                 resource_id=organization_id)
    await db.commit()
    return org


# ── Owner (doc 18) ───────────────────────────────────────────────────────────

def accepts_new_members(org: OrganizationORM | None) -> bool:
    """Invitations can be created, resent, linked or accepted only by an active organization
    without a pending closure request."""
    return bool(org) and getattr(org, "status", "active") == "active" and org.closure_requested_at is None


async def _eligible_owner(db: AsyncSession, organization_id: str, user_id: str | None) -> UserORM | None:
    """An active, non-removed admin of this organization."""
    if not user_id:
        return None
    return (await db.execute(
        select(UserORM).where(
            UserORM.id == user_id,
            UserORM.organization_id == organization_id,
            UserORM.role == CompanyRole.ADMIN.value,
            UserORM.is_active == True,  # noqa: E712
            UserORM.removed_at.is_(None),
        )
    )).scalar_one_or_none()


async def transfer_ownership(
    db: AsyncSession, *, organization_id: str, actor_user_id: str, new_owner_user_id: str,
) -> tuple[OrganizationORM, UserORM, UserORM]:
    """Owner → another active admin. The previous owner stays an admin. COMMITS.

    The caller has verified the actor's password. Runs under ``lock_organization``, so it is
    serialised with demotions/deactivations of the new owner and with a concurrent transfer.
    Returns (organization, previous_owner, new_owner).
    """
    from app.core.team_policy import TeamRuleError
    from app.services.audit_service import record_audit

    org = await lock_organization(db, organization_id)
    if not org or org.owner_user_id != actor_user_id:
        await db.rollback()
        raise TeamRuleError("owner_required", 403)
    if new_owner_user_id == actor_user_id:
        await db.rollback()
        raise TeamRuleError("invalid_new_owner", 422, field="new_owner_user_id")
    new_owner = await _eligible_owner(db, organization_id, new_owner_user_id)
    if new_owner is None:
        await db.rollback()
        raise TeamRuleError("invalid_new_owner", 422, field="new_owner_user_id")
    previous = (await db.execute(select(UserORM).where(UserORM.id == actor_user_id))).scalar_one()
    org.owner_user_id = new_owner.id
    record_audit(db, organization_id=organization_id, actor_user_id=actor_user_id,
                 action="organization.ownership_transferred", resource_type="organization",
                 resource_id=organization_id, metadata={"from_user_id": actor_user_id, "to_user_id": new_owner.id})
    await db.commit()
    return org, previous, new_owner


async def reassign_owner_by_platform(
    db: AsyncSession, *, organization_id: str, new_owner_user_id: str,
) -> tuple[OrganizationORM, str | None, UserORM]:
    """Platform rescue: make an active admin the owner. Does NOT commit (the platform audit
    entry commits). Returns (organization, previous_owner_id, new_owner)."""
    from app.core.team_policy import TeamRuleError

    org = await lock_organization(db, organization_id)
    if not org:
        raise TeamRuleError("organization_not_found", 404, "Company not found")
    new_owner = await _eligible_owner(db, organization_id, new_owner_user_id)
    if new_owner is None:
        await db.rollback()
        raise TeamRuleError(
            "invalid_new_owner", 422,
            "The new owner must be an active admin of this company. Use recover-admin first if needed.",
        )
    previous = org.owner_user_id
    org.owner_user_id = new_owner.id
    await db.flush()
    return org, previous, new_owner
