"""RelayAI AI workflow (docs/recovery/langgraph-all.md §9–§16; doc 25 = phase P3).

A deterministic-first, proposal-only LangGraph workflow. The graph never writes business data,
sends messages or changes tickets: nodes read through ports (short database sessions), call the
LLM through the gateway and return typed state. Persisting the outcome is the service's job
(``ai_workflow_runner.finalize_run``, doc 29).

It is the only workflow: the original graph ("v1") was removed in P13 (doc 35).
"""
