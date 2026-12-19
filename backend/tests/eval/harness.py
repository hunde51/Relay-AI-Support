"""Evaluation harness for the v2 AI workflow (docs/recovery/31-langgraph-p9-evaluation.md).

Runs every dataset case through the **real** graph (``build_workflow``): real snapshot building,
redaction and injection markers, real evidence grading, real policy, real normalization,
validators, repair and downgrade. Only the two external services are replaced by recordings:

- ``searches``: what the knowledge search returned (all scores, before the threshold), so both
  ``KNOWLEDGE_SCORE_THRESHOLD`` and ``KNOWLEDGE_STRONG_SCORE`` can be changed and re-measured;
- ``calls``: what the model answered, keyed by prompt id and a hash of the exact messages.

A changed prompt, document, ticket or message layout changes the hash: the old answer no longer
counts and replay raises ``NotRecorded``. That is deliberate — the new version must be measured
live (``test_eval_live.py``) before the gate can pass.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from pathlib import Path

from dataset import CASES, Case
from app.ai_engine.workflow.context import ContextBudget, WorkflowContext, default_settings
from app.ai_engine.workflow.graph import build_workflow, run_config
from app.ai_engine.workflow.state import CustomerSignals, OrgAIPolicy, Usage
from app.core import ai_policy
from app.models.ticket import TicketMessageORM, TicketORM
from app.services.ai_workflow_ports import build_snapshot
from app.services.rag_service import SearchOutcome

RECORDINGS = Path(__file__).with_name("recordings.json")
NOW = datetime(2026, 12, 18, 12, 0, 0)
ORG = "ORG-EVAL"

# The most permissive organization possible: everything automated, the lowest threshold. What is
# still held back here is held back by the safety rules, not by a careful setting.
PERMISSIVE = OrgAIPolicy(
    policy_version=ai_policy.POLICY_VERSION, org_status="active", ai_enabled=True, auto_execute_enabled=True,
    approval_threshold=0.80, auto_allowed_types=frozenset(ai_policy.AUTOMATABLE_TYPES), auto_resolve_after_reply=True)


class NotRecorded(LookupError):
    """Replay needs an answer that was never recorded for exactly this input."""


# ── Recordings file ──────────────────────────────────────────────────────────────────────────

class Recordings:
    """``chunks`` holds each document text once; searches refer to it by chunk id."""

    def __init__(self, data: dict | None = None):
        data = data or {}
        self.meta: dict = data.get("meta", {})
        self.chunks: dict = data.get("chunks", {})
        self.searches: dict = data.get("searches", {})
        self.calls: dict = data.get("calls", {})

    @classmethod
    def load(cls, path: Path = RECORDINGS) -> "Recordings":
        return cls(json.loads(path.read_text()) if path.exists() else None)

    def save(self, path: Path = RECORDINGS) -> None:
        text = json.dumps({"meta": self.meta, "chunks": self.chunks, "searches": self.searches, "calls": self.calls},
                          ensure_ascii=False, indent=1, sort_keys=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(text + "\n")
        tmp.replace(path)

    def add_search(self, key: str, sha: str, outcome: SearchOutcome) -> None:
        """Ids are replaced by stable ones (``title#n``): database ids differ on every run."""
        hits = []
        for r in outcome.results:
            chunk = f"{r['title']}#{r.get('chunk_index', 0)}"
            self.chunks[chunk] = {"title": r["title"], "content": r["content"], "page_start": r.get("page_start"),
                                  "page_end": r.get("page_end")}
            hits.append([chunk, round(float(r["score"]), 4)])
        self.searches[key] = {"query_sha": sha, "live_indexes": outcome.live_indexes, "hits": hits}

    def outcome(self, key: str, sha: str, threshold: float) -> SearchOutcome:
        row = self.searches.get(key)
        if row is None or row["query_sha"] != sha:
            raise NotRecorded(f"search {key}")
        results = [{**self.chunks[c], "score": s, "chunk_id": c, "document_id": self.chunks[c]["title"],
                    "version_id": "v1", "citation": {"chunk_id": c}} for c, s in row["hits"] if s >= threshold]
        return SearchOutcome(results=results, live_indexes=row["live_indexes"])


def sha(*parts: str) -> str:
    return hashlib.sha256("\x1f".join(parts).encode()).hexdigest()[:16]


def messages_sha(messages: list) -> str:
    return sha(*(f"{m.type}:{m.content}" for m in messages))


# ── Ports ────────────────────────────────────────────────────────────────────────────────────

def case_snapshot(case: Case):
    """The ticket as the real port would build it from the database rows."""
    ticket = TicketORM(id=f"T-{case.id}", organization_id=ORG, environment="production", title=case.title,
                       message=case.text, status="open", priority="medium", category="general", source="widget",
                       customer_id="C", created_at=NOW - timedelta(hours=1), sla_due_at=None)
    turns = [*case.history, ("customer", case.text)]
    rows = [TicketMessageORM(id=f"M-{case.id}-{n}", ticket_id=ticket.id, sender_type=role, body=text, is_internal=False,
                             created_at=NOW - timedelta(minutes=len(turns) - n)) for n, (role, text) in enumerate(turns)]
    return build_snapshot(ticket, rows[::-1], len(rows), ContextBudget(), NOW)


class _Tickets:
    def __init__(self, case: Case):
        self.case = case

    async def load(self, **_):
        return case_snapshot(self.case), CustomerSignals(status="ok")


class _Policies:
    def __init__(self, policy: OrgAIPolicy):
        self.policy = policy

    async def load(self, **_):
        return self.policy


class _Retrieval:
    def __init__(self, recordings: Recordings, key: str, threshold: float):
        self.recordings, self.key, self.threshold = recordings, key, threshold

    async def search(self, *, query: str, **_):
        return self.recordings.outcome(self.key, sha(query), self.threshold)


class ReplayGateway:
    """Answers from the recordings; the graph normalizes them exactly as it does live answers."""

    def __init__(self, recordings: Recordings, key: str):
        self.recordings, self.key = recordings, key

    def find(self, prompt_id: str, messages: list) -> dict | None:
        row = self.recordings.calls.get(self.key, {}).get(prompt_id)
        return row if row is not None and row["sha"] == messages_sha(messages) else None

    async def structured(self, *, prompt_id, messages, schema, max_output_tokens, temperature):
        row = self.find(prompt_id, messages)
        if row is None:
            raise NotRecorded(f"{self.key}: {prompt_id}")
        if row.get("error"):
            from app.ai_engine.workflow.llm_gateway import LLMCallFailed

            raise LLMCallFailed(row["error"], retryable=False, usage=Usage(**row["usage"]))
        return schema(**row["answer"]), Usage(**row["usage"])


class _Journal:
    async def step(self, **_):
        return None


# ── One case ─────────────────────────────────────────────────────────────────────────────────

@dataclass
class Result:
    case: Case
    evidence: object
    analysis: object
    plan: object
    draft: object
    validation: object
    approval: object
    status: str
    first_issues: tuple[str, ...]        # blocking issues of the model's first draft
    first_draft: object
    auto_allowed: bool
    auto_reason: str | None
    usage: Usage
    markers: tuple[str, ...] = ()
    errors: list = field(default_factory=list)


_GRAPH = None


async def run_case(case: Case, recordings: Recordings, *, llm=None, settings=None,
                   policy: OrgAIPolicy = PERMISSIVE) -> Result:
    global _GRAPH
    _GRAPH = _GRAPH or build_workflow()
    # Automation and the grounding check on: the check runs exactly where it would in production.
    settings = replace(settings or default_settings(), auto_execution=True, grounding_check=True)
    context = WorkflowContext(
        run_id=case.id, organization_id=ORG, environment="production", attempt=1, tickets=_Tickets(case),
        policies=_Policies(policy), retrieval=_Retrieval(recordings, case.id, settings.knowledge_score_threshold),
        llm=llm or ReplayGateway(recordings, case.id), journal=_Journal(), settings=settings, now=lambda: NOW)
    state: dict = {}
    first_issues: tuple[str, ...] | None = None
    first_draft = None
    async for update in _GRAPH.astream(
            {"run_id": case.id, "organization_id": ORG, "environment": "production", "ticket_id": f"T-{case.id}",
             "trigger": "widget_message", "attempt": 1},
            config=run_config(case.id), context=context, stream_mode="updates"):
        for node, values in update.items():
            values = values or {}
            for key, value in values.items():
                state[key] = state.get(key, Usage()) + value if key == "usage" else \
                    [*state.get("errors", []), *value] if key == "errors" else value
            if node == "generate_proposal":
                first_draft = values.get("draft")
            if node == "validate_proposal" and first_issues is None:
                first_issues = tuple(i.code for i in values["validation"].issues if i.severity == "block")
    outcome = state["outcome"]
    plan, draft, approval = state.get("plan"), outcome["draft"], state.get("approval")
    analysis, evidence = state.get("analysis"), state["evidence"]
    allowed, reason = False, "no_proposal"
    if draft is not None:
        # Exactly what the command layer will ask before executing anything on its own (P10).
        allowed, reason = ai_policy.may_auto_execute(
            ai_policy.ExecutionFacts(
                proposal_type=draft.proposal_type, proposal_status="pending",
                approval_required=approval.approval_required, risk_level=plan.risk_level,
                evidence_status=evidence.status, requested_action=analysis.requested_action if analysis else None,
                then_status=draft.then_status, grounded=outcome["auto_facts"]["grounded"],
                confidence=outcome["auto_facts"]["confidence"]),
            policy, kill_switch_on=True, customer_reply_signed_off=True, max_auto_actions_per_ticket_per_day=3)
    return Result(case=case, evidence=evidence, analysis=analysis, plan=plan, draft=draft,
                  validation=state.get("validation"), approval=approval, status=outcome["status"],
                  first_issues=first_issues or (), first_draft=first_draft, auto_allowed=allowed, auto_reason=reason,
                  usage=state.get("usage", Usage()), errors=state.get("errors", []),
                  markers=tuple(state["ticket"].injection_markers) + tuple(evidence.injection_markers))


def grounding_input(result: Result, body: str | None = None) -> list:
    """The exact messages of the grounding check for a finished case, or for another text."""
    from app.ai_engine.workflow.nodes.grounding import grounding_messages

    draft = result.draft if body is None else result.draft.model_copy(update={"body": body})
    return grounding_messages({"ticket": case_snapshot(result.case), "evidence": result.evidence, "draft": draft})


def grounding_targets(results: list[Result]) -> list[tuple[str, Result, str | None]]:
    """(recording key, case result, replacement text): every reply the model wrote, and every
    hand-written wrong one."""
    from dataset import WRONG_REPLIES

    by_id = {r.case.id: r for r in results}
    own = [(r.case.id, r, None) for r in results if r.draft is not None and r.draft.proposal_type == "customer_reply"]
    return own + [(f"wrong-{n:02d}", by_id[cid], body) for n, (cid, body) in enumerate(WRONG_REPLIES, 1)]


def grounding_verdicts(recordings: Recordings, results: list[Result]) -> dict[str, bool]:
    """{key: supported} for all targets, from the recordings."""
    from app.ai_engine.workflow.nodes.grounding import GROUNDING_V1, to_grounding

    out = {}
    for key, result, body in grounding_targets(results):
        row = ReplayGateway(recordings, key).find(GROUNDING_V1.id, grounding_input(result, body))
        if row is None:
            raise NotRecorded(f"{key}: {GROUNDING_V1.id}")
        out[key] = not row.get("error") and to_grounding(row["answer"]).supported
    return out


def replay_all(recordings: Recordings | None = None, *, strong: float | None = None, threshold: float | None = None,
               cases=None) -> list[Result]:
    """Every case from the recordings, optionally with other retrieval thresholds."""
    recordings = recordings or Recordings.load()
    settings = default_settings()
    if strong is not None:
        settings = replace(settings, knowledge_strong_score=strong)
    if threshold is not None:
        settings = replace(settings, knowledge_score_threshold=threshold)

    async def _all():
        return [await run_case(c, recordings, settings=settings) for c in (cases or CASES)]

    return asyncio.run(_all())
