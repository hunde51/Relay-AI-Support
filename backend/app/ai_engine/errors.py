"""Error classification for AI runs and LLM calls (shared by the v1 graph service and the
v2 workflow, doc 25). Messages are customer-safe: raw provider text is never returned."""
from __future__ import annotations

_RUN_ERROR_MAX_CHARS = 500
_PROVIDER_MODULES = ("google", "langchain_google_genai")


def safe_run_error(exc: BaseException) -> str:
    """A non-empty, customer-safe ``ai_runs.error`` for a failed run (doc 21).

    Provider, timeout and connection failures get a fixed message, so raw provider text
    (quota details, request ids) is never stored. Other errors keep their own message;
    one with an empty message (``str(TimeoutError())`` is ``""``) gets its class name.
    """
    seen: set[int] = set()
    e: BaseException | None = exc
    provider_error = False
    while e is not None and id(e) not in seen:
        seen.add(id(e))
        name = type(e).__name__
        if isinstance(e, TimeoutError) or "Timeout" in name:
            return "ai_timeout: The AI provider did not respond in time."
        if isinstance(e, ConnectionError) or name in ("ConnectError", "NetworkError", "RemoteProtocolError"):
            return "ai_unavailable: The AI provider could not be reached."
        if type(e).__module__.split(".")[0] in _PROVIDER_MODULES:
            provider_error = True
            if getattr(e, "code", None) == 429:
                return "ai_rate_limited: The AI provider's quota or rate limit was reached."
            if isinstance(getattr(e, "code", None), int) and 500 <= e.code < 600:
                # The provider's own outage (e.g. 503 overloaded): temporary, so the run is retried.
                return "ai_unavailable: The AI provider is temporarily unavailable."
        e = e.__cause__ or e.__context__
    if provider_error:
        return "ai_provider_error: The AI provider returned an error."
    if type(exc).__module__.split(".")[0] in ("sqlalchemy", "asyncpg"):
        return "ai_run_failed: A database error occurred."      # its text can repeat row values
    message = str(exc).strip()
    if message:
        return message[:_RUN_ERROR_MAX_CHARS]
    return f"ai_run_failed: {type(exc).__name__}"


_RETRYABLE_CODES = ("ai_timeout", "ai_unavailable", "ai_rate_limited")
_DB_TRANSIENT = ("OperationalError", "InterfaceError", "ConnectionDoesNotExistError",
                 "CannotConnectNowError", "TooManyConnectionsError")


def run_error_code(exc: BaseException) -> tuple[str, bool]:
    """(error code, retryable) for a failed attempt (doc langgraph-all §21.2).

    Retryable: provider timeouts, connection errors and rate limits, transient database errors,
    and the Celery soft time limit. Everything else (provider 4xx, programming errors, tenant
    errors) is permanent and is never retried.
    """
    name = type(exc).__name__
    if name == "SoftTimeLimitExceeded":
        return "ai_run_deadline", True
    if name in _DB_TRANSIENT:
        return "db_unavailable", True
    message = safe_run_error(exc)
    code = message.split(":", 1)[0] if ":" in message else "ai_run_failed"
    if code not in ("ai_timeout", "ai_unavailable", "ai_rate_limited", "ai_provider_error",
                    "ai_run_failed", "ticket_unavailable"):
        code = "ai_run_failed"
    return code, code in _RETRYABLE_CODES
