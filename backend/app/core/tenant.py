"""Tenant identity helpers.

resolve_org_id returns the verified organization ID from the current user.
It no longer falls back to a shared default organization — missing identity
is a caller error that should produce a 401/403, not an implicit shared tenant.

The DEFAULT_ORG_ID constant is kept here (not imported from seed.py) only for
any legacy code that still references it. New code must not use it.
"""

# Legacy constant — do not use in new code
DEFAULT_ORG_ID = "ORG-DEFAULT000000"


def resolve_org_id(current_user: dict | None = None, fallback: str | None = None) -> str:
    """Return the verified org ID from current_user.

    Raises ValueError if no identity is present and no explicit fallback is
    provided. Callers that still pass fallback= are legacy; they should be
    updated to handle missing identity with a 401/403 instead.
    """
    if current_user and current_user.get("organization_id"):
        return current_user["organization_id"]
    if fallback is not None:
        return fallback
    raise ValueError("No authenticated organization identity — cannot resolve org ID")


def assert_org_access(resource_org_id: str | None, current_user: dict | None = None) -> None:
    if current_user and resource_org_id and resource_org_id != resolve_org_id(current_user):
        raise PermissionError("Forbidden")
