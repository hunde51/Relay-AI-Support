"""RelayAI AI workflow v2 (docs/recovery/langgraph-all.md §9–§16; doc 25 = phase P3).

A deterministic-first, proposal-only LangGraph workflow. The graph never writes business data,
sends messages or changes tickets: nodes read through ports (short database sessions), call the
LLM through the gateway and return typed state. Persisting the outcome is the service's job
(``ai_run_service``, P7).

Not used by production yet: ``ai_service`` still runs the v1 graph until the cut-over (P7,
``AI_WORKFLOW_VERSION``). This package must not import ``app.ai_engine.graph`` / ``agents``.
"""
