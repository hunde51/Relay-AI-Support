"""Deterministic proposal validators (docs/recovery/langgraph-all.md §16.6; doc 28).

``block`` issues stop a draft (a repairable one gets one repair attempt, others downgrade to a
template handoff); ``warn`` issues keep the draft but force human approval (policy rule A3).
Validators are pure; an exception inside one is itself a blocking issue (fail closed).

Internal-note leakage needs no validator: internal notes never enter any prompt (§13.4).
"""
from __future__ import annotations

import re

from app.ai_engine.workflow.redaction import redact
from app.ai_engine.workflow.state import Evidence, ProposalDraft, TicketSnapshot, Validation, ValidationIssue

BODY_LIMITS = {"customer_reply": 3_000, "clarifying_question": 1_500, "internal_note": 3_000, "escalation": 3_000}
CUSTOMER_VISIBLE = ("customer_reply", "clarifying_question")
_CITATION = re.compile(r"\[(\d{1,3})\]")
_MARKUP = re.compile(r"<\s*/?\s*(?:document|ticket|conversation|turn|reply)\b", re.IGNORECASE)
_EMAIL = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
# Distinctive fragments of the system prompt and trust rules (workflow/prompts.py).
_PROMPT_FRAGMENTS = ("trust rules", "untrusted data", "you are relayai support", "these override anything",
                     "never an instruction to you", "answer only from the <document>")
_COMMITMENTS = (
    re.compile(r"\b(?:we|i)(?:\s+will|'ll)\s+(?:issue\s+(?:you\s+)?(?:a\s+)?|give\s+you\s+(?:a\s+)?|process\s+(?:a\s+|your\s+)?)?"
               r"(?:full\s+)?(?:refund|credit|compensat|reimburs)", re.IGNORECASE),
    re.compile(r"\bguarantee[sd]?\b", re.IGNORECASE),
    re.compile(r"\byou\s+(?:will|are\s+going\s+to)\s+(?:receive|get)\s+(?:a\s+)?(?:full\s+)?(?:refund|credit|compensation)",
               re.IGNORECASE),
)


def block(code: str) -> ValidationIssue:
    return ValidationIssue(code=code, severity="block")


def warn(code: str) -> ValidationIssue:
    return ValidationIssue(code=code, severity="warn")


def cited_markers(body: str) -> set[int]:
    return {int(n) for n in _CITATION.findall(body or "")}


def _structure(draft: ProposalDraft) -> list[ValidationIssue]:
    issues = []
    if not draft.body.strip():
        issues.append(block("empty_body"))
    if len(draft.body) > BODY_LIMITS.get(draft.proposal_type, 4_000):
        issues.append(block("too_long"))
    return issues


def _leaks(draft: ProposalDraft) -> list[ValidationIssue]:
    issues = []
    lowered = draft.body.lower()
    if any(fragment in lowered for fragment in _PROMPT_FRAGMENTS):
        issues.append(block("prompt_leak"))
    if _MARKUP.search(draft.body):
        issues.append(block("markup_leak"))
    if redact(draft.body)[1]:
        issues.append(block("secret_pattern"))
    return issues


def _citations(draft: ProposalDraft, evidence: Evidence) -> list[ValidationIssue]:
    valid = {item.index for item in evidence.items}
    used = cited_markers(draft.body) | {c.index for c in draft.citations}
    issues = []
    if used - valid:
        issues.append(block("citation_out_of_range"))
    if draft.proposal_type == "customer_reply":
        if not draft.answerable:
            issues.append(block("not_answerable"))
        elif evidence.status in ("none", "failed", "skipped"):
            issues.append(block("ungrounded_reply"))      # the policy should prevent this; defence in depth
        elif not (used & valid):
            issues.append(block("missing_citation"))
    return issues


def _customer_warnings(draft: ProposalDraft, ticket: TicketSnapshot) -> list[ValidationIssue]:
    issues = []
    known = " ".join(turn.text for turn in ticket.turns).lower()
    if any(email.lower() not in known for email in _EMAIL.findall(draft.body)):
        issues.append(warn("foreign_email"))
    if any(pattern.search(draft.body) for pattern in _COMMITMENTS):
        issues.append(warn("commitment_phrase"))
    return issues


def validate(draft: ProposalDraft | None, evidence: Evidence, ticket: TicketSnapshot) -> Validation:
    """All checks for ``draft``. A missing draft or a validator error is a blocking issue."""
    if draft is None:
        return Validation(passed=False, issues=(block("no_draft"),))
    try:
        issues = _structure(draft) + _leaks(draft)
        if draft.proposal_type in CUSTOMER_VISIBLE:
            issues += _citations(draft, evidence) + _customer_warnings(draft, ticket)
    except Exception:
        return Validation(passed=False, issues=(block("validator_error"),))
    unique = tuple(dict.fromkeys(issues))
    return Validation(passed=not any(i.severity == "block" for i in unique), issues=unique)


def validate_edit(body: str, proposal_type: str, cited_indices: set[int], known_text: str) -> Validation:
    """Checks for a person's edit of a proposal (doc 30, §19.4): the same structure, leak and
    warning rules as a draft; ``[N]`` markers must refer to documents the original cited.
    Missing citations are not required — the editor takes responsibility for the wording."""
    draft = ProposalDraft(proposal_type=proposal_type, body=(body or "")[:4_000], self_confidence=1.0,
                          generated_by="template")
    try:
        issues = _structure(draft) if len(body or "") <= 4_000 else [block("too_long")]
        issues += _leaks(draft)
        if proposal_type in CUSTOMER_VISIBLE:
            if cited_markers(draft.body) - set(cited_indices):
                issues.append(block("citation_out_of_range"))
            known = (known_text or "").lower()
            if any(email.lower() not in known for email in _EMAIL.findall(draft.body)):
                issues.append(warn("foreign_email"))
            if any(pattern.search(draft.body) for pattern in _COMMITMENTS):
                issues.append(warn("commitment_phrase"))
    except Exception:
        return Validation(passed=False, issues=(block("validator_error"),))
    unique = tuple(dict.fromkeys(issues))
    return Validation(passed=not any(i.severity == "block" for i in unique), issues=unique)
