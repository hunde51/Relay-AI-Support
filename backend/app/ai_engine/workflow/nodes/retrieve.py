"""``retrieve_evidence`` (docs/recovery/langgraph-all.md §12.4, §15).

Organization- and environment-scoped knowledge search through the retrieval port, then a
deterministic evidence grade:

| status       | meaning                                                                  |
|--------------|--------------------------------------------------------------------------|
| ``failed``   | the search failed after the port's retry (reason = error code)           |
| ``none``     | ``kb_empty`` (no live index) or ``below_threshold`` (nothing relevant)   |
| ``weak``     | matches exist, but the top score is below ``knowledge_strong_score``     |
| ``sufficient`` | top score ≥ ``knowledge_strong_score`` and at least one result fits    |

Only the results actually placed in the prompt (``build_context(...).used_results``) are kept as
evidence; they are the only citable ones. A failure never raises: it is ``failed`` evidence, and
the policy then never sends a customer reply (§14.3).
"""
from __future__ import annotations

import logging

from app.ai_engine.workflow.context import RetrievalUnavailable, WorkflowSettings
from app.ai_engine.workflow.journal import instrumented
from app.ai_engine.workflow.markers import find_markers
from app.ai_engine.workflow.state import Evidence, EvidenceItem, NodeError, TicketSnapshot
from app.core import knowledge_policy as kp
from app.core.metrics import ai_retrieval_top_score, ai_retrieval_total

logger = logging.getLogger(__name__)


def retrieval_query(ticket: TicketSnapshot) -> str | None:
    """Title + the customer's latest message (never the whole history, never internal notes)."""
    text = f"{ticket.title}\n{ticket.latest_customer_text or ''}".strip()[: kp.QUERY_MAX_CHARS].strip()
    return text if len(text) >= kp.QUERY_MIN_CHARS else None


def grade_evidence(outcome, settings: WorkflowSettings) -> Evidence:
    """Pure: ``rag_service.SearchOutcome`` → ``Evidence``."""
    from app.services.rag_service import build_context

    if outcome.live_indexes == 0:
        return Evidence(status="none", reason="kb_empty")
    if not outcome.results:
        return Evidence(status="none", reason="below_threshold")
    bundle = build_context(outcome.results)
    if not bundle.used_results:
        return Evidence(status="none", reason="context_overflow")
    top_score = max(float(r.get("score") or 0.0) for r in outcome.results)
    items = tuple(
        EvidenceItem(index=int(r["context_index"]), chunk_id=str(r.get("chunk_id") or ""),
                     document_id=str(r.get("document_id") or ""), version_id=str(r.get("version_id") or ""),
                     title=str(r.get("title") or r.get("source") or ""), score=float(r.get("score") or 0.0),
                     citation=dict(r.get("citation") or {}))
        for r in bundle.used_results
    )
    markers = find_markers(f"{r.get('title') or ''}\n{r.get('content') or ''}" for r in bundle.used_results)
    sufficient = top_score >= settings.knowledge_strong_score
    return Evidence(status="sufficient" if sufficient else "weak", reason=None if sufficient else "low_score",
                    top_score=round(top_score, 4), items=items, context_text=bundle.text, injection_markers=markers)


def _summary(update: dict) -> dict:
    evidence = update["evidence"]
    return {"status": evidence.status, "reason": evidence.reason, "results": len(evidence.items),
            "top_score": evidence.top_score, "markers": len(evidence.injection_markers)}


def _observe(evidence: Evidence) -> None:
    ai_retrieval_total.labels(grade=evidence.status, reason=evidence.reason or "none").inc()
    if evidence.top_score is not None and evidence.items:
        ai_retrieval_top_score.observe(evidence.top_score)
    logger.info("ai.retrieval", extra={"grade": evidence.status, "reason": evidence.reason,
                                       "results": len(evidence.items), "top_score": evidence.top_score})


@instrumented("retrieve_evidence", summarize=_summary)
async def retrieve_evidence(state, runtime) -> dict:
    update = await _retrieve(state, runtime.context)
    _observe(update["evidence"])
    return update


async def _retrieve(state, ctx) -> dict:
    query = retrieval_query(state["ticket"])
    if query is None:
        return {"evidence": Evidence(status="none", reason="empty_query")}
    try:
        outcome = await ctx.retrieval.search(organization_id=ctx.organization_id, environment=ctx.environment,
                                             query=query, top_k=ctx.settings.retrieval_top_k)
    except RetrievalUnavailable as exc:
        return {"evidence": Evidence(status="failed", reason=exc.code),
                "errors": [NodeError(node="retrieve_evidence", code=exc.code, retryable=exc.retryable)]}
    return {"evidence": grade_evidence(outcome, ctx.settings)}
