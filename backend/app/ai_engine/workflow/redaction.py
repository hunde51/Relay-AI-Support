"""Redaction before any prompt (docs/recovery/langgraph-all.md §22.3).

Customers paste secrets into tickets. These patterns are masked before the text reaches the LLM
(or a journal summary): RelayAI API and widget keys, bearer/JWT tokens, payment card numbers
(13–19 digits passing the Luhn check) and ``password: …`` style values. Only the number of masked
values is recorded, never the values.
"""
from __future__ import annotations

import re

_RELAYAI_KEY = re.compile(r"\brelayai_(?:live|test)_[0-9a-f]{8}_[A-Za-z0-9_\-]{16,}")
_WIDGET_KEY = re.compile(r"\bwidget_[A-Za-z0-9]{4,}_[A-Za-z0-9_\-]{16,}")
_JWT = re.compile(r"\beyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}")
_BEARER = re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._\-]{20,}")
_SECRET_VALUE = re.compile(r"(?i)\b(password|passwd|pwd|secret|api[_ -]?key|token)\s*[:=]\s*(\S+)")
_CARD_CANDIDATE = re.compile(r"(?<![\d-])(?:\d[ -]?){12,18}\d(?![\d-])")


def _luhn_ok(digits: str) -> bool:
    total, double = 0, False
    for ch in reversed(digits):
        n = int(ch)
        if double:
            n = n * 2 - 9 if n > 4 else n * 2
        total += n
        double = not double
    return total % 10 == 0


def redact(text: str | None) -> tuple[str, int]:
    """(masked text, number of masked values). Never raises."""
    if not text:
        return text or "", 0
    count = 0

    def mask(kind: str):
        def _sub(match: re.Match) -> str:
            nonlocal count
            count += 1
            return f"[REDACTED:{kind}]"
        return _sub

    text = _RELAYAI_KEY.sub(mask("api_key"), text)
    text = _WIDGET_KEY.sub(mask("widget_key"), text)
    text = _JWT.sub(mask("token"), text)
    text = _BEARER.sub(mask("token"), text)

    def secret_value(match: re.Match) -> str:
        nonlocal count
        if match.group(2).startswith("[REDACTED:"):
            return match.group(0)
        count += 1
        return f"{match.group(1)}: [REDACTED:secret]"

    text = _SECRET_VALUE.sub(secret_value, text)

    def card(match: re.Match) -> str:
        nonlocal count
        digits = re.sub(r"\D", "", match.group(0))
        if 13 <= len(digits) <= 19 and _luhn_ok(digits):
            count += 1
            return "[REDACTED:card]"
        return match.group(0)

    text = _CARD_CANDIDATE.sub(card, text)
    return text, count
