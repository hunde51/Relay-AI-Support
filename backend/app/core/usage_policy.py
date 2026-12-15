"""Usage and billing definitions (doc 16).

One place for what counts, in which period, and what is billable.

Billing period
    UTC calendar month, ``YYYY-MM``. A new period starts at 00:00 UTC on the 1st simply by writing
    to a new ``usage_records`` row; no reset job. Periods before the current one are closed: they
    change only through reconciliation adjustments. Stripe billing-cycle alignment is out of scope.

Billable API request
    A ``/v1`` request authenticated with a valid, active key of the **production** environment that
    returns any status except 5xx and 429. Test-key requests are logged but not billable. Requests
    with a missing or invalid key are not attributed to an organization (HTTP metrics only).
    Portal (JWT) requests are not API usage.

Tickets
    A production ticket counts once, when its creation commits (ledger key ``ticket_created:<id>``).
    Test tickets are recorded as non-billable and are never limited.

AI runs
    A successful run counts once (ledger key ``ai_run:<id>``). Failed runs record their tokens as a
    non-billable ``ai_run_failed`` event. Runs on test tickets are non-billable.
"""

from __future__ import annotations

import math
import re
from datetime import UTC, datetime

from app.core.ticket_policy import TicketRuleError

PERIOD_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
MONTHS_MIN = 1
MONTHS_MAX = 24

PRODUCTION = "production"
TEST = "test"
ENVIRONMENTS = (TEST, PRODUCTION)

# Ledger event types.
EV_TICKET_CREATED = "ticket_created"
EV_AI_RUN = "ai_run"
EV_AI_RUN_FAILED = "ai_run_failed"
EV_ADJUSTMENT = "adjustment"
EVENT_TYPES = (EV_TICKET_CREATED, EV_AI_RUN, EV_AI_RUN_FAILED, EV_ADJUSTMENT)

COST_PRICED = "priced"
COST_UNPRICED = "unpriced"
COST_STATUSES = (COST_PRICED, COST_UNPRICED)

# Aggregate counters kept in usage_records (production / billable totals only).
COUNTERS = (
    "tickets_created",
    "ai_runs_executed",
    "llm_prompt_tokens",
    "llm_completion_tokens",
    "api_requests",
)
MONEY_SCALE = 6  # Numeric(12, 6): micro-dollars

UNITS = {
    "tickets": "tickets_per_month",
    "api_requests": "requests_per_month",
    "api_rate_limit": "requests_per_minute",
    "knowledge_docs": "documents",
    "ai_runs": "runs_per_month",
}

MESSAGES = {
    "invalid_period": "period must be YYYY-MM and not in the future.",
    "invalid_months": f"months must be between {MONTHS_MIN} and {MONTHS_MAX}.",
    "monthly_quota_exceeded": "Your organization has used its monthly API request quota.",
    "price_exists": "A price for this model with this effective date already exists.",
    "invalid_price": "Prices must be zero or more, with at most 6 decimal places.",
}


class UsageRuleError(TicketRuleError):
    """Rendered by the ticket rule handler as {"detail": {"code", "message", ...}}."""

    def __init__(self, code: str, status_code: int = 422, message: str | None = None, *,
                 headers: dict | None = None, **extra):
        super().__init__(code, status_code, message or MESSAGES.get(code, code), **extra)
        self.headers = headers


# ── Periods ──────────────────────────────────────────────────────────────────


def utc_now() -> datetime:
    """Naive UTC (the database stores naive UTC datetimes)."""
    return datetime.now(UTC).replace(tzinfo=None)


def period_of(moment: datetime) -> str:
    return f"{moment.year:04d}-{moment.month:02d}"


def current_period(now: datetime | None = None) -> str:
    return period_of(now or utc_now())


def validate_period(period: str | None, *, now: datetime | None = None) -> str:
    """``None`` → current period. Anything not ``YYYY-MM`` or in the future → 422 invalid_period."""
    if period is None:
        return current_period(now)
    if not isinstance(period, str) or not PERIOD_RE.match(period) or period > current_period(now):
        raise UsageRuleError("invalid_period", 422)
    return period


def validate_months(months: int) -> int:
    if not isinstance(months, int) or isinstance(months, bool) or not MONTHS_MIN <= months <= MONTHS_MAX:
        raise UsageRuleError("invalid_months", 422)
    return months


def _split(period: str) -> tuple[int, int]:
    year, month = period.split("-")
    return int(year), int(month)


def shift_period(period: str, months: int) -> str:
    year, month = _split(period)
    index = year * 12 + (month - 1) + months
    return f"{index // 12:04d}-{index % 12 + 1:02d}"


def periods_back(months: int, now: datetime | None = None) -> list[str]:
    """The last ``months`` periods, oldest first, ending with the current one."""
    cur = current_period(now)
    return [shift_period(cur, -i) for i in range(months - 1, -1, -1)]


def period_bounds(period: str) -> tuple[datetime, datetime]:
    """[start, end) of a period as naive UTC datetimes."""
    year, month = _split(period)
    start = datetime(year, month, 1)
    ny, nm = _split(shift_period(period, 1))
    return start, datetime(ny, nm, 1)


def seconds_until_next_period(now: datetime | None = None) -> int:
    now = now or utc_now()
    _, end = period_bounds(period_of(now))
    return max(1, math.ceil((end - now).total_seconds()))


def is_closed(period: str, now: datetime | None = None) -> bool:
    return period < current_period(now)


# ── Definitions ──────────────────────────────────────────────────────────────


def is_billable_request(environment: str | None, status_code: int) -> bool:
    """A /v1 request of a production key, any status except 5xx and 429."""
    return (environment or PRODUCTION) == PRODUCTION and status_code < 500 and status_code != 429


def check_count(value, name: str = "count") -> int:
    """Increments and token counts are integers ≥ 0, otherwise ValueError."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be an integer >= 0, got {value!r}")
    return value
