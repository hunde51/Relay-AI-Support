"""Company-portal RBAC: the single source of truth for roles and permissions.

Exactly three company roles exist (persisted on ``users.role`` and
``invitations.role``, enforced by DB CHECK constraints):

  admin      — company administrator: members, invitations, settings, billing,
               plus everything a developer can do.
  developer  — technical work: API keys, integrations, webhooks, widget keys,
               knowledge base, support tickets and AI runs.
  viewer     — read-only access to dashboards, usage, analytics, support
               activity and knowledge-base content.

Reads are granted to every active member by ``require_portal_user``; anything
that creates, changes or deletes data must name a ``Permission`` through
``require_permission`` (``app/api/auth.py``) or ``has_permission`` in
services. Never compare role strings elsewhere.

Company owner (doc 18): exactly one active admin per organization is its owner
(``organizations.owner_user_id``). Owner is not a role: the owner's role is ``admin``. The
permissions in ``OWNER_ONLY_PERMISSIONS`` additionally require being the owner (closure,
company caps, ownership transfer, granting / taking away admin rights).

Platform administration is NOT a company role: it uses its own accounts
(``platform_admins``), secret and JWT audience (``app/api/platform_admin.py``)
and can never be obtained through a company role or invitation.
"""
from __future__ import annotations

from enum import Enum


class CompanyRole(str, Enum):
    ADMIN = "admin"
    DEVELOPER = "developer"
    VIEWER = "viewer"


class Permission(str, Enum):
    # Administration (admin only)
    MEMBERS_MANAGE = "members:manage"            # list/change role/deactivate/reactivate/remove
    INVITATIONS_MANAGE = "invitations:manage"    # create/list/resend/revoke
    ORG_SETTINGS_MANAGE = "org:settings"         # workspace, AI, notification settings
    ORG_CLOSURE = "org:closure"                  # request / cancel organization closure (owner)
    BILLING_MANAGE = "billing:manage"            # company caps below the entitlement (owner)
    ORG_OWNERSHIP_TRANSFER = "org:ownership"     # transfer ownership (owner)
    ADMINS_MANAGE = "admins:manage"              # invite/promote/reactivate admins; demote/deactivate/remove another admin (owner)
    USAGE_COSTS_READ = "usage:costs"             # cost fields, AI cost breakdown, request logs (doc 16)
    AI_ACTIONS_APPROVE = "ai:approve"            # approve/reject/execute customer-affecting AI actions
    WIDGET_KEYS_REVOKE = "widget_keys:revoke"
    CUSTOMERS_ADMIN = "customers:admin"          # merge / erase customers (doc 15)
    # Technical work (admin + developer)
    TICKETS_WRITE = "tickets:write"              # tickets and messages
    CUSTOMERS_WRITE = "customers:write"          # create / update / archive customers (doc 15)
    AI_RUN = "ai:run"                            # run the AI pipeline / tools on a ticket
    KNOWLEDGE_WRITE = "knowledge:write"
    API_KEYS_WRITE = "api_keys:write"            # create / rotate / revoke (org-owned keys)
    INTEGRATIONS_MANAGE = "integrations:manage"  # email and other integrations
    WEBHOOKS_MANAGE = "webhooks:manage"
    WIDGET_KEYS_MANAGE = "widget_keys:manage"


_DEVELOPER_PERMISSIONS = frozenset({
    Permission.TICKETS_WRITE,
    Permission.CUSTOMERS_WRITE,
    Permission.AI_RUN,
    Permission.KNOWLEDGE_WRITE,
    Permission.API_KEYS_WRITE,
    Permission.INTEGRATIONS_MANAGE,
    Permission.WEBHOOKS_MANAGE,
    Permission.WIDGET_KEYS_MANAGE,
})

ROLE_PERMISSIONS: dict[CompanyRole, frozenset[Permission]] = {
    CompanyRole.ADMIN: frozenset(Permission),
    CompanyRole.DEVELOPER: _DEVELOPER_PERMISSIONS,
    CompanyRole.VIEWER: frozenset(),  # read-only via require_portal_user
}

# Admin-role permissions that also require being the organization's owner (doc 18).
OWNER_ONLY_PERMISSIONS: frozenset[Permission] = frozenset({
    Permission.ORG_CLOSURE,
    Permission.BILLING_MANAGE,
    Permission.ORG_OWNERSHIP_TRANSFER,
    Permission.ADMINS_MANAGE,
})

PORTAL_ROLES: tuple[str, ...] = tuple(r.value for r in CompanyRole)
# Admins may invite or assign any of the three roles; inviting or assigning ``admin`` also
# needs ADMINS_MANAGE (owner only).
INVITABLE_ROLES: tuple[str, ...] = PORTAL_ROLES


def parse_role(value: str | None) -> CompanyRole | None:
    try:
        return CompanyRole(value)
    except ValueError:
        return None


def has_permission(role: str | CompanyRole | None, permission: Permission, *, is_owner: bool = False) -> bool:
    """Unknown or legacy role strings get no permissions at all (fail closed).

    Owner-only permissions also need ``is_owner`` (the caller is ``organizations.owner_user_id``).
    """
    parsed = role if isinstance(role, CompanyRole) else parse_role(role)
    if parsed is None or permission not in ROLE_PERMISSIONS[parsed]:
        return False
    return is_owner if permission in OWNER_ONLY_PERMISSIONS else True


def roles_with(permission: Permission) -> tuple[str, ...]:
    return tuple(r.value for r in CompanyRole if permission in ROLE_PERMISSIONS[r])
