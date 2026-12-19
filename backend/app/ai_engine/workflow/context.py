"""Runtime context and ports (docs/recovery/langgraph-all.md §13.7).

Everything a node needs that is not data lives here, never in state: the read ports (each call
opens and closes its own short database session), the LLM gateway, the run journal, settings and
the clock. LangGraph passes it to nodes as ``runtime.context`` (``context_schema``).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable, Protocol

from app.ai_engine.workflow.state import CustomerSignals, OrgAIPolicy, TicketSnapshot, Usage


class TicketUnavailable(LookupError):
    """The run's ticket does not exist in the run's organization and environment (permanent)."""

    code = "ticket_unavailable"


class RetrievalUnavailable(RuntimeError):
    """Knowledge search failed after the port's own retry. ``code`` is safe to store."""

    def __init__(self, code: str, *, retryable: bool):
        super().__init__(code)
        self.code = code
        self.retryable = retryable


class TenantMismatch(RuntimeError):
    """The state and the runtime context name different tenants. Never expected: it means a bug
    or a corrupted run, so the run fails instead of continuing."""


@dataclass(frozen=True)
class ContextBudget:
    """How much conversation a run may read (§13.5)."""

    max_turns: int = 20
    max_turn_chars: int = 2_000
    max_total_chars: int = 8_000


@dataclass(frozen=True)
class WorkflowSettings:
    """Immutable per-run snapshot of everything configurable the workflow uses."""

    graph_version: str
    prompt_versions: dict[str, str]
    model: str
    budget: ContextBudget = field(default_factory=ContextBudget)
    retrieval_top_k: int = 5
    knowledge_score_threshold: float = 0.63
    knowledge_strong_score: float = 0.72                 # calibrated in P9 (doc 31)
    run_max_total_tokens: int = 40_000
    grounding_check: bool = False                        # AI_GROUNDING_CHECK (P10)
    auto_execution: bool = False                         # AI_AUTO_EXECUTION_ENABLED (P10)


class TicketContextPort(Protocol):
    async def load(self, *, organization_id: str, environment: str, ticket_id: str,
                   budget: ContextBudget) -> tuple[TicketSnapshot, CustomerSignals]: ...


class PolicyConfigPort(Protocol):
    async def load(self, *, organization_id: str) -> OrgAIPolicy: ...


class RetrievalPort(Protocol):
    async def search(self, *, organization_id: str, environment: str, query: str,
                     top_k: int) -> "SearchOutcome": ...   # rag_service.SearchOutcome


class LLMGateway(Protocol):
    async def structured(self, *, prompt_id: str, messages: list, schema: type,
                         max_output_tokens: int, temperature: float) -> tuple[object, Usage]: ...


class RunJournal(Protocol):
    async def step(self, *, node: str, status: str, started_at: datetime, duration_ms: int,
                   summary: dict, error_code: str | None = None) -> None: ...


@dataclass(frozen=True)
class WorkflowContext:
    run_id: str
    organization_id: str          # must equal state["organization_id"] (assert_same_tenant)
    environment: str              # must equal state["environment"]
    attempt: int
    tickets: TicketContextPort
    policies: PolicyConfigPort
    retrieval: RetrievalPort
    llm: LLMGateway
    journal: RunJournal
    settings: WorkflowSettings
    now: Callable[[], datetime]


def assert_same_tenant(state: dict, context: WorkflowContext) -> None:
    """Every node calls this first (invariant I1/I2): the tenant comes from the run record and
    cannot drift between the input state and the runtime context."""
    if (state.get("organization_id"), state.get("environment")) != (context.organization_id, context.environment):
        raise TenantMismatch("workflow state and runtime context name different tenants")
    if state.get("run_id") != context.run_id:
        raise TenantMismatch("workflow state and runtime context name different runs")


def default_settings(model: str | None = None) -> WorkflowSettings:
    """Settings snapshot from ``core.config`` for one run."""
    from app.ai_engine.workflow.prompts import prompt_versions
    from app.core.config import settings

    return WorkflowSettings(
        graph_version=_graph_version(),
        prompt_versions=prompt_versions(),
        model=model or settings.LLM_MODEL,
        knowledge_score_threshold=float(settings.KNOWLEDGE_SCORE_THRESHOLD),
        knowledge_strong_score=float(settings.KNOWLEDGE_STRONG_SCORE),
        grounding_check=bool(settings.AI_GROUNDING_CHECK),
        auto_execution=bool(settings.AI_AUTO_EXECUTION_ENABLED),
    )


def _graph_version() -> str:
    from app.ai_engine.workflow.graph import GRAPH_VERSION

    return GRAPH_VERSION
