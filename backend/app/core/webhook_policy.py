"""Webhook business rules (doc 17): event catalog, limits, retry schedule, statuses,
error codes and the URL safety rules.

Pure policy: no database access. ``resolve_host`` is the only I/O and tests replace it
with a fake resolver, so no test ever performs a real DNS lookup.
"""
from __future__ import annotations

import asyncio
import ipaddress
import socket
from dataclasses import dataclass
from urllib.parse import urlsplit

from app.core.config import settings
from app.core.ticket_policy import TicketRuleError

API_VERSION = "2026-12-15"

# ── Event catalog ────────────────────────────────────────────────────────────
# Exactly the events the ticket service emits (doc 14 + this change). ticket.updated keeps
# firing for every change it covered before; the specific events fire next to it.
# The ai.* events (doc 33) carry ids and types only, never the AI's text.
EVENT_CATALOG: tuple[str, ...] = (
    "ticket.created",
    "ticket.updated",
    "ticket.resolved",
    "ticket.closed",
    "ticket.reopened",
    "ticket.assigned",
    "ticket.escalated",
    "ai.proposal.created",
    "ai.proposal.executed",
)
TEST_EVENT = "webhook.test"  # internal: sent only by the test action, never subscribable

# ── Environments, statuses ───────────────────────────────────────────────────
ENV_PRODUCTION, ENV_TEST, ENV_ALL = "production", "test", "all"
ENDPOINT_ENVIRONMENTS = (ENV_PRODUCTION, ENV_TEST, ENV_ALL)

EP_ACTIVE, EP_PAUSED, EP_DISABLED, EP_DELETED = "active", "paused", "disabled", "deleted"
ENDPOINT_STATUSES = (EP_ACTIVE, EP_PAUSED, EP_DISABLED, EP_DELETED)

D_PENDING, D_DELIVERING, D_RETRYING = "pending", "delivering", "retrying"
D_DELIVERED, D_FAILED, D_CANCELED = "delivered", "failed", "canceled"
DELIVERY_STATUSES = (D_PENDING, D_DELIVERING, D_RETRYING, D_DELIVERED, D_FAILED, D_CANCELED)
OPEN_STATUSES = (D_PENDING, D_RETRYING)
TERMINAL_STATUSES = (D_DELIVERED, D_FAILED, D_CANCELED)

# ── Limits ───────────────────────────────────────────────────────────────────
MAX_ENDPOINTS = 10                    # per organization, not deleted
URL_MAX = 2048
DESCRIPTION_MAX = 200
PAYLOAD_MAX_BYTES = 256 * 1024
RESPONSE_READ_MAX = 64 * 1024
RESPONSE_STORE_MAX = 1024
CONNECT_TIMEOUT = 5.0
TOTAL_TIMEOUT = 10.0
SECRET_PREFIX = "whsec_"
SECRET_OVERLAP_HOURS = 24
SIGNATURE_TOLERANCE_SECONDS = 300     # documented for receivers

# ── Delivery schedule ────────────────────────────────────────────────────────
# Delay after failed attempt 1, 2, … 7. Attempt 8 is the last one: 8 attempts in total.
RETRY_SCHEDULE: tuple[int, ...] = (60, 300, 1800, 7200, 21600, 43200, 86400)
MAX_ATTEMPTS = len(RETRY_SCHEDULE) + 1
MANUAL_RETRY_ATTEMPTS = 3             # one bonus window per manual retry: now, +1 min, +5 min
RETRY_AFTER_MAX = 3600
STALE_DELIVERING_SECONDS = 120
MAINTENANCE_DISPATCH_GRACE_SECONDS = 30
ORG_INACTIVE_CANCEL_HOURS = 72
ORG_INACTIVE_RECHECK_SECONDS = 900
AUTO_DISABLE_DAYS = 3
AUTO_DISABLE_MIN_FAILURES = 20
RETENTION_DAYS = 30
RETRYABLE_STATUSES = frozenset({408, 429})

MESSAGES = {
    "invalid_webhook_url": "The webhook URL is not allowed.",
    "invalid_webhook_event": "Unknown or duplicate webhook event.",
    "webhook_events_required": "Choose at least one event.",
    "webhook_endpoint_limit_reached": f"An organization can have at most {MAX_ENDPOINTS} webhook endpoints.",
    "webhook_endpoint_not_found": "Webhook endpoint not found.",
    "webhook_delivery_not_found": "Webhook delivery not found.",
    "delivery_not_retryable": "This delivery cannot be retried.",
    "webhook_endpoint_not_active": "The webhook endpoint is not active.",
    "invalid_webhook_description": f"The description can have at most {DESCRIPTION_MAX} characters.",
}
URL_REASONS = {
    "scheme": "Only https URLs are allowed.",
    "credentials": "The URL must not contain a user name or password.",
    "too_long": f"The URL can have at most {URL_MAX} characters.",
    "invalid": "The URL is not valid.",
    "resolves_to_private": "The URL points to a private, local or reserved address.",
    "unresolvable": "The URL's host name could not be resolved.",
}


class WebhookRuleError(TicketRuleError):
    """Rendered by the shared rule-error handler as {"detail": {"code", "message", ...}}."""

    def __init__(self, code: str, status_code: int = 422, message: str | None = None, **extra):
        super().__init__(code, status_code, message or MESSAGES.get(code, code), **extra)


def url_error(reason: str) -> WebhookRuleError:
    return WebhookRuleError("invalid_webhook_url", 422, URL_REASONS.get(reason), reason=reason)


# ── Events ───────────────────────────────────────────────────────────────────

def validate_events(events: list[str] | None) -> list[str]:
    if not events:
        raise WebhookRuleError("webhook_events_required")
    seen: list[str] = []
    for ev in events:
        if not isinstance(ev, str) or ev not in EVENT_CATALOG or ev in seen:
            raise WebhookRuleError("invalid_webhook_event", event=ev if isinstance(ev, str) else None)
        seen.append(ev)
    return seen


def endpoint_matches(endpoint_environment: str | None, event_environment: str) -> bool:
    env = endpoint_environment or ENV_ALL
    return env == ENV_ALL or env == event_environment


# ── Retry schedule ───────────────────────────────────────────────────────────

def retry_delay(attempt: int, max_attempts: int, retry_after: int | None = None) -> int | None:
    """Seconds before the next attempt after failed attempt ``attempt``, or None when exhausted.

    The first window is the 8-attempt schedule; each manual retry opens a window of 3
    attempts (immediately, then +1 min, +5 min). Retry-After is honoured up to 1 hour.
    """
    if attempt >= max_attempts:
        return None
    window_start = 0 if max_attempts <= MAX_ATTEMPTS else max_attempts - MANUAL_RETRY_ATTEMPTS
    index = max(0, min(attempt - window_start - 1, len(RETRY_SCHEDULE) - 1))
    delay = RETRY_SCHEDULE[index]
    if retry_after is not None:
        delay = max(delay, min(max(retry_after, 0), RETRY_AFTER_MAX))
    return delay


def is_retryable_status(status: int) -> bool:
    return status in RETRYABLE_STATUSES or status >= 500


def parse_retry_after(value: str | None) -> int | None:
    if not value:
        return None
    try:
        return max(0, int(value.strip()))
    except ValueError:
        from email.utils import parsedate_to_datetime

        try:
            from app.models.base import utc_now

            when = parsedate_to_datetime(value).replace(tzinfo=None)
            return max(0, int((when - utc_now()).total_seconds()))
        except Exception:
            return None


# ── URL safety ───────────────────────────────────────────────────────────────

_CGNAT = ipaddress.ip_network("100.64.0.0/10")
_NAT64 = ipaddress.ip_network("64:ff9b::/96")
_NAT64_LOCAL = ipaddress.ip_network("64:ff9b:1::/48")
_ULA = ipaddress.ip_network("fc00::/7")
_TEREDO = ipaddress.ip_network("2001::/32")


# Never a webhook target, whatever WEBHOOK_ALLOW_PRIVATE_TARGETS says: cloud metadata and host
# services (AWS/GCP/Azure/OpenStack 169.254.169.254 sits in link-local; AWS IPv6, Azure wire
# server, Alibaba), link-local, unspecified and multicast addresses.
_METADATA = {ipaddress.ip_address(a) for a in ("fd00:ec2::254", "168.63.129.16", "100.100.100.200")}


def _plain(addr: ipaddress.IPv4Address | ipaddress.IPv6Address):
    """The IPv4 address hidden in a mapped / NAT64 / 6to4 IPv6 address, else the address."""
    if isinstance(addr, ipaddress.IPv6Address):
        if addr.ipv4_mapped is not None:
            return addr.ipv4_mapped
        if addr in _NAT64:
            return ipaddress.IPv4Address(int(addr) & 0xFFFFFFFF)
        if addr.sixtofour is not None:
            return addr.sixtofour
    return addr


def is_never_allowed_ip(value: str | ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    try:
        addr = ipaddress.ip_address(value) if isinstance(value, str) else value
    except ValueError:
        return True
    addr = _plain(addr)
    return addr in _METADATA or addr.is_link_local or addr.is_unspecified or addr.is_multicast


def is_blocked_ip(value: str | ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """True for every address a webhook must never reach (loopback, private, link-local …)."""
    try:
        addr = ipaddress.ip_address(value) if isinstance(value, str) else value
    except ValueError:
        return True
    if isinstance(addr, ipaddress.IPv6Address):
        if addr.ipv4_mapped is not None:
            return is_blocked_ip(addr.ipv4_mapped)
        if addr in _NAT64:
            return is_blocked_ip(ipaddress.IPv4Address(int(addr) & 0xFFFFFFFF))
        if addr in _NAT64_LOCAL or addr in _TEREDO or addr in _ULA:
            return True
        if addr.sixtofour is not None:
            return is_blocked_ip(addr.sixtofour)
    elif addr in _CGNAT:
        return True
    return (
        not addr.is_global
        or addr.is_loopback
        or addr.is_private
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
        or addr.is_unspecified
    )


def insecure_allowed() -> bool:
    return settings.ENVIRONMENT == "development" and bool(getattr(settings, "WEBHOOK_ALLOW_INSECURE", False))


def private_targets_allowed() -> bool:
    return settings.ENVIRONMENT != "production" and bool(getattr(settings, "WEBHOOK_ALLOW_PRIVATE_TARGETS", False))


@dataclass(frozen=True)
class Target:
    url: str
    scheme: str
    host: str          # as written (lower-case), used for Host and TLS SNI
    port: int
    ip: str            # validated address the connection is pinned to


def parse_url(url: str) -> tuple[str, str, int]:
    """Syntax rules only. Returns (scheme, host, port)."""
    if not isinstance(url, str) or not url.strip():
        raise url_error("invalid")
    url = url.strip()
    if len(url) > URL_MAX:
        raise url_error("too_long")
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise url_error("invalid")
    scheme = (parts.scheme or "").lower()
    if scheme != "https" and not (scheme == "http" and insecure_allowed()):
        raise url_error("scheme")
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        raise url_error("credentials")
    host = (parts.hostname or "").lower().rstrip(".")
    if not host or any(c.isspace() for c in url):
        raise url_error("invalid")
    return scheme, host, port or (443 if scheme == "https" else 80)


async def resolve_host(host: str, port: int) -> list[str]:
    """DNS lookup (replaced by a fake resolver in tests)."""
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return list(dict.fromkeys(info[4][0] for info in infos))


async def check_url(url: str) -> Target:
    """Every URL rule, including DNS: used on create, on URL change, on resume and before
    every delivery. Raises 422 invalid_webhook_url with a ``reason``."""
    scheme, host, port = parse_url(url)
    try:
        literal = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        literal = None
    if literal is not None:
        addresses = [str(literal)]
    else:
        try:
            addresses = await resolve_host(host, port)
        except (OSError, UnicodeError):
            addresses = []
        if not addresses:
            raise url_error("unresolvable")
    if any(is_never_allowed_ip(a) for a in addresses):
        raise url_error("resolves_to_private")
    if not private_targets_allowed() and any(is_blocked_ip(a) for a in addresses):
        raise url_error("resolves_to_private")
    return Target(url=url.strip(), scheme=scheme, host=host.strip("[]"), port=port, ip=addresses[0])


def validate_description(description: str | None) -> str | None:
    if description is None:
        return None
    description = description.strip()
    if len(description) > DESCRIPTION_MAX:
        raise WebhookRuleError("invalid_webhook_description")
    return description or None


def validate_environment(environment: str | None, default: str = ENV_PRODUCTION) -> str:
    env = environment or default
    if env not in ENDPOINT_ENVIRONMENTS:
        raise WebhookRuleError("invalid_webhook_environment", message="environment must be production, test or all.")
    return env
