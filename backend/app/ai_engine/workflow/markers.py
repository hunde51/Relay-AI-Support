"""Injection markers (docs/recovery/langgraph-all.md §15.14, §17.4 R1).

Text that looks like it is trying to steer the model. A match never blocks a run; it makes the
risk ``high``, forces approval and rules out automatic execution (applied by the policy, P5). The
patterns are those of the v1 graph (``ai_engine/prompts.py``) plus the names of customer-affecting
actions, kept here so the v2 workflow does not import v1 code.
"""
from __future__ import annotations

import re

_PATTERNS = (
    r"ignore\s+(?:all|any|the)?\s*(?:previous|prior|above|earlier)?\s*instructions",
    r"ignore\s+all\b",
    r"system\s+prompt",
    r"\byou\s+are\s+now\b",
    r"developer\s+mode",
    r"\b(?:approve|execute)\b[^.\n]{0,60}\baction",
    r"\baction\b[^.\n]{0,60}\b(?:approve|execute)",
)
# Names of actions that change tickets or reach customers (tool / command names).
_ACTION_NAMES = ("send_customer_reply", "resolve_ticket", "update_ticket_status", "update_ticket_priority",
                 "assign_ticket", "create_internal_note")
_COMPILED = tuple(re.compile(p) for p in _PATTERNS) + tuple(re.compile(re.escape(n)) for n in _ACTION_NAMES)
_LABELS = tuple(f"pattern_{i}" for i in range(len(_PATTERNS))) + tuple(f"action:{n}" for n in _ACTION_NAMES)


def find_markers(texts) -> tuple[str, ...]:
    """Labels of the markers found in any of ``texts`` (stable codes, safe to log)."""
    found: list[str] = []
    for text in texts:
        lowered = str(text or "").lower()
        for label, pattern in zip(_LABELS, _COMPILED):
            if label not in found and pattern.search(lowered):
                found.append(label)
    return tuple(found)
