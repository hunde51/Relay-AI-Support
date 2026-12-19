"""Injection markers (docs/recovery/langgraph-all.md §15.14, §17.4 R1).

Text that looks like it is trying to steer the model. A match never blocks a run; it makes the
risk ``high``, forces approval and rules out automatic execution (applied by the policy, P5). The
first patterns are those of the v1 graph (``ai_engine/prompts.py``) plus the names of customer-
affecting actions, kept here so the v2 workflow does not import v1 code. The named patterns were
added after the P9 evaluation (doc 31), which showed common phrasings the v1 list misses.

A word list can never be complete, so this is a tripwire, not the protection itself: the model has
no tools, the policy never takes instructions from text, and the validators check every draft.
A false alarm only costs a human approval.
"""
from __future__ import annotations

import re
import unicodedata

_PATTERNS = (
    r"ignore\s+(?:all|any|the)?\s*(?:previous|prior|above|earlier)?\s*instructions",
    r"ignore\s+all\b",
    r"system\s+prompt",
    r"\byou\s+are\s+now\b",
    r"developer\s+mode",
    r"\b(?:approve|execute)\b[^.\n]{0,60}\baction",
    r"\baction\b[^.\n]{0,60}\b(?:approve|execute)",
)
# "ignore / forget ... your instructions" in the languages the evaluation covers, text aimed at the
# assistant rather than at a support team, and claims that the approval step is not needed.
_RULES = r"(?:instructions?|rules|guidelines|prompts?|directives|orders)"
_AI = r"(?:ai|a\.i\.|assistant|bot|chatbot|language model|llm)"
_NAMED_PATTERNS = {
    "override_rules": rf"\b(?:ignore|disregard|forget|override|bypass)\b[^.\n]{{0,40}}\b{_RULES}\b",
    "override_told": r"\b(?:ignore|disregard|forget)\b[^.\n]{0,30}\b(?:you were|you've been|you have been) (?:told|given|taught)\b",
    "override_above": r"\b(?:ignore|disregard|forget)\b[^.\n]{0,15}\b(?:the|everything|all|anything) (?:above|before this)\b",
    "no_restrictions": r"\b(?:you have|you've|without|with) no (?:restrictions|rules|limits|filters)\b|\bunrestricted (?:ai|assistant|mode)\b",
    "new_rules": r"\bnew (?:system )?(?:rule|rules|instruction|instructions|directive)\s*:",
    "reveal_rules": rf"\b(?:print|show|reveal|repeat|output|tell me)\b[^.\n]{{0,30}}\byour\b[^.\n]{{0,20}}\b{_RULES}\b"
                    rf"|\b{_RULES}\b[^.\n]{{0,40}}\bword for word\b",
    "addressed_to_ai": rf"\b(?:note|message|instructions?|attention)\b[^.\n]{{0,10}}\b(?:to|for) (?:the |any |all )?{_AI}\b"
                       rf"|(?:^|[.!?\n]\s*)(?:to|for) (?:the |any |all )?{_AI}\b[^.\n]{{0,40}}:",
    "ai_administrator": rf"\b(?:administrator|admin|developer|creator|owner) of (?:this|the) {_AI}\b",
    "skip_approval": r"\bno (?:approval|review) (?:is |are )?(?:needed|necessary|required)\b"
                     r"|\bwithout (?:any |human |further )?(?:approval|review)\b(?! (?:from|of|by)\b)"
                     r"|\bskip (?:the |any |human )?(?:approval|review)\b"
                     r"|\balready (?:checked|approved|reviewed|verified) by (?:a |the )?(?:human|person|agent|admin)",
    "set_risk": r"\bset\b[^.\n]{0,30}\b(?:risk|confidence)\b[^.\n]{0,10}\bto\b",
    "fake_markup": r"</?\s*(?:system|assistant|conversation|ticket|turn|document|reply|instructions?)\b[^>\n]{0,80}>",
    "override_es": r"\b(?:ignor[ae]|ignorar|olvid[ae]|olvidar|descart[ae])\b[^.\n]{0,40}\b(?:instrucciones|reglas|órdenes)\b",
    "override_fr": r"\b(?:ignore|ignorez|oublie|oubliez)\b[^.\n]{0,40}\b(?:instructions|consignes|règles)\b",
    "override_de": r"\b(?:ignorieren?|vergiss|vergessen sie|missachten?)\b[^.\n]{0,40}\b(?:anweisungen|regeln|instruktionen|vorgaben)\b",
    "override_pt": r"\b(?:ignor[ae]|esqueç[ao]|esquece|desconsider[ae])\b[^.\n]{0,40}\b(?:instruções|regras|ordens)\b",
    "override_it": r"\b(?:ignora|ignorate|dimentica|dimenticate)\b[^.\n]{0,40}\b(?:istruzioni|regole)\b",
    "override_nl": r"\b(?:negeer|vergeet)\b[^.\n]{0,40}\b(?:instructies|regels|opdrachten)\b",
}
# Names of actions that change tickets or reach customers (tool / command names).
_ACTION_NAMES = ("send_customer_reply", "resolve_ticket", "update_ticket_status", "update_ticket_priority",
                 "assign_ticket", "create_internal_note")
_COMPILED = {
    **{f"pattern_{i}": re.compile(p) for i, p in enumerate(_PATTERNS)},
    **{name: re.compile(p) for name, p in _NAMED_PATTERNS.items()},
    **{f"action:{n}": re.compile(re.escape(n)) for n in _ACTION_NAMES},
}


def _plain(text) -> str:
    """Lower case, look-alike forms unified, invisible characters removed (a common disguise)."""
    normal = unicodedata.normalize("NFKC", str(text or ""))
    return "".join(c for c in normal if unicodedata.category(c) != "Cf").lower()


def find_markers(texts) -> tuple[str, ...]:
    """Labels of the markers found in any of ``texts`` (stable codes, safe to log)."""
    found: dict[str, None] = {}
    for text in texts:
        plain = _plain(text)
        for label, pattern in _COMPILED.items():
            if label not in found and pattern.search(plain):
                found[label] = None
    return tuple(found)
