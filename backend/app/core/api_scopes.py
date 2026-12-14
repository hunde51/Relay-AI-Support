"""API-key scopes and environments — the single source of truth.

Scopes are least-privilege grants for customer backends calling ``/v1``.
Only scopes backed by an existing ``/v1`` endpoint can be granted
(``GRANTABLE_SCOPES``); the rest are reserved names for planned endpoints and
are refused at creation (``scope_not_available``) so a key never carries a
permission that silently means nothing. Existing keys keep whatever they
were stored with; reserved scopes on them are inert because no route checks
them. When a reserved scope becomes grantable, a migration removes it from
existing keys first, so no key silently gains access (doc 15: customers:*).
"""
from __future__ import annotations

from enum import Enum


class APIKeyScope(str, Enum):
    TICKETS_READ = "tickets:read"
    TICKETS_WRITE = "tickets:write"

    CUSTOMERS_READ = "customers:read"
    CUSTOMERS_WRITE = "customers:write"

    KNOWLEDGE_READ = "knowledge:read"
    KNOWLEDGE_WRITE = "knowledge:write"

    WEBHOOKS_READ = "webhooks:read"
    WEBHOOKS_WRITE = "webhooks:write"

    USAGE_READ = "usage:read"


class APIKeyEnvironment(str, Enum):
    TEST = "test"
    PRODUCTION = "production"


ALL_SCOPES: frozenset[str] = frozenset(s.value for s in APIKeyScope)

# Scopes enforced by at least one /v1 route (see app/api/external.py).
GRANTABLE_SCOPES: frozenset[str] = frozenset({
    APIKeyScope.TICKETS_READ.value,
    APIKeyScope.TICKETS_WRITE.value,
    APIKeyScope.CUSTOMERS_READ.value,   # /v1/customers (doc 15)
    APIKeyScope.CUSTOMERS_WRITE.value,  # /v1/customers create/update (doc 15)
    APIKeyScope.KNOWLEDGE_READ.value,
})

RESERVED_SCOPES: frozenset[str] = ALL_SCOPES - GRANTABLE_SCOPES

ENVIRONMENTS: frozenset[str] = frozenset(e.value for e in APIKeyEnvironment)

# Secret prefixes: the environment is visible in the key itself.
KEY_PREFIX_BY_ENV = {
    APIKeyEnvironment.TEST.value: "relayai_test_",
    APIKeyEnvironment.PRODUCTION.value: "relayai_live_",
}
ENV_BY_KEY_PREFIX = {v: k for k, v in KEY_PREFIX_BY_ENV.items()}
LEGACY_KEY_PREFIX = "relay_"
