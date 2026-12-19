"""Phase P12 — logs, metrics and operations (docs/recovery/34-langgraph-p12-operations.md,
docs/recovery/langgraph-all.md §24, §26 P12; D14)."""
import asyncio
import json
import logging
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from datetime import timedelta
from pathlib import Path

import pytest
from prometheus_client import REGISTRY
from sqlalchemy import select, update

from app.ai_engine.workflow.llm_gateway import GeminiGateway, LLMCallFailed, TokenBudget
from app.core import config, log_context
from app.core.config import settings
from app.core.logging_config import _JsonFormatter
from app.models.ai import AIRunORM, AIStepORM, AISuggestedActionORM, AIToolCallORM
from app.models.base import utc_now
from app.services import ai_command_service as commands
from app.services import ai_run_service
from test_langgraph_p7_finalize import REPLY_TEXT, get, new_ticket, org, process, q, start, v2  # noqa: F401

BACKEND = Path(__file__).resolve().parents[1]


def value(name, **labels) -> float:
    return REGISTRY.get_sample_value(name, labels) or 0.0


class Grows:
    """``with Grows("metric", label=...) as g`` → ``g.by`` is how much the sample grew."""

    def __init__(self, name, **labels):
        self.args = (name, labels)

    def __enter__(self):
        self.before = value(self.args[0], **self.args[1])
        return self

    def __exit__(self, *_):
        self.by = value(self.args[0], **self.args[1]) - self.before


def lines(caplog) -> list[dict]:
    return [json.loads(_JsonFormatter().format(r)) for r in caplog.records]


async def _fresh(*_):
    return None


# ── Logs ─────────────────────────────────────────────────────────────────────────────────────

def test_every_log_line_of_a_run_carries_its_ids_and_no_content(client, session_factory, org, v2, caplog, monkeypatch):  # noqa: F811
    monkeypatch.setattr(commands, "staleness", _fresh)
    caplog.set_level(logging.DEBUG, logger="app")
    tid = new_ticket(client, org, title="TITLE-FIXTURE", message="BODY-FIXTURE how do I export? mail me at fixture@example.com")
    run_id = start(session_factory, tid)
    caplog.clear()
    process(session_factory, run_id)
    logged = lines(caplog)
    assert logged and {x.get("run_id") for x in logged} == {run_id}
    names = [x["msg"] for x in logged]
    for wanted in ("ai.run.claimed", "ai.node.completed", "ai.retrieval", "ai.policy.decision", "ai.run.finalized"):
        assert wanted in names
    claimed, final = logged[names.index("ai.run.claimed")], logged[names.index("ai.run.finalized")]
    assert claimed["attempt"] == 1 and claimed["org"] == org["organization_id"] and claimed["queue_age_ms"] >= 0
    assert final["status"] == "completed" and "duration_ms" in final
    decision = logged[names.index("ai.policy.decision")]
    assert decision["proposal_type"] == "customer_reply" and decision["approval_required"] is True

    [p] = get(session_factory, AISuggestedActionORM, AISuggestedActionORM.ticket_id == tid)
    r = client.post(f"/ai/actions/{p.id}/approve", json={"execute": True}, headers=org["h"])
    assert r.status_code == 200, r.text
    logged = lines(caplog)
    [executed] = [x for x in logged if x["msg"] == "ai.proposal.executed"]
    assert (executed["proposal_id"], executed["run_id"], executed["decision_mode"]) == (p.id, run_id, "human")
    assert re.fullmatch("[0-9a-f]{32}", executed["request_id"])
    text = json.dumps(logged, ensure_ascii=False) + " ".join(r.getMessage() for r in caplog.records)
    for content in ("TITLE-FIXTURE", "BODY-FIXTURE", "fixture@example.com", REPLY_TEXT, "Settings → Data", "Export guide"):
        assert content not in text


def test_the_request_is_joined_to_the_run_it_started(client, session_factory, org, v2, caplog):  # noqa: F811
    caplog.set_level(logging.INFO, logger="app")
    tid = new_ticket(client, org)
    out = client.post(f"/ai/tickets/{tid}/run", headers=org["h"])
    assert out.status_code == 200, out.text
    [enqueued] = [x for x in lines(caplog) if x["msg"] == "ai.run.enqueued"]
    assert enqueued["run_id"] == out.json()["run_id"] and len(enqueued["request_id"]) == 32
    assert log_context.current() == {}                                   # nothing leaks out of the request


def test_log_fields_are_an_allow_list_and_context_is_nested():
    make = logging.getLogRecordFactory()
    with log_context.bound(run_id="R1", request_id="Q1"):
        with log_context.bound(run_id="R2", org=None):
            record = make("app.x", logging.INFO, "f", 1, "event", (), None)
        assert log_context.current() == {"run_id": "R1", "request_id": "Q1"}
    record.body, record.reason, record.results, record.approval_required = "SECRET", "x" * 500, 0, False
    out = json.loads(_JsonFormatter().format(record))
    assert out["run_id"] == "R2" and out["request_id"] == "Q1" and "SECRET" not in json.dumps(out)
    assert len(out["reason"]) == 200 and out["results"] == 0 and out["approval_required"] is False


def test_database_errors_do_not_contain_row_values():
    from app.db.database import engine

    assert engine.sync_engine.hide_parameters is True

    from sqlalchemy.exc import IntegrityError

    from app.ai_engine.errors import run_error_code, safe_run_error

    class CheckViolationError(Exception):
        pass
    try:
        try:
            raise CheckViolationError("violates check\nDETAIL:  Failing row contains (T1, BODY-FIXTURE\nsecond line).")
        except CheckViolationError as cause:
            raise IntegrityError("INSERT", {}, cause, hide_parameters=True) from cause
    except IntegrityError as exc:
        assert "FIXTURE" in str(exc)                                      # what used to be stored and logged
        assert "FIXTURE" not in safe_run_error(exc) and run_error_code(exc) == ("ai_run_failed", False)
        record = logging.LogRecord("app", logging.ERROR, "f", 1, "failed", (), sys.exc_info())
    out = json.loads(_JsonFormatter().format(record))["exc"]
    assert "FIXTURE" not in out and "second line" not in out
    assert "violates check" in out and "[SQL: INSERT]" in out             # still useful


# ── Metrics ──────────────────────────────────────────────────────────────────────────────────

def test_a_run_and_its_approval_are_counted(client, session_factory, org, v2, monkeypatch):  # noqa: F811
    monkeypatch.setattr(commands, "staleness", _fresh)
    tid = new_ticket(client, org)
    run_id = start(session_factory, tid)
    P = "relayai_ai_proposals_total"
    with Grows("relayai_ai_runs_total", status="success", trigger="manual") as runs, \
         Grows("relayai_ai_run_duration_seconds_count", outcome="completed") as duration, \
         Grows("relayai_ai_queue_age_seconds_count") as age, \
         Grows("relayai_ai_node_duration_seconds_count", node="analyze_ticket", status="completed") as node, \
         Grows("relayai_ai_retrieval_total", grade="sufficient", reason="none") as search, \
         Grows("relayai_ai_policy_decisions_total", proposal_type="customer_reply", reason="A1:not_automated") as policy, \
         Grows(P, status="pending", decision_mode="none") as pending, \
         Grows("relayai_ai_duplicate_deliveries_total") as duplicate:
        process(session_factory, run_id)
        process(session_factory, run_id)
    assert [g.by for g in (runs, duration, age, node, search, policy, pending, duplicate)] == [1] * 8
    [p] = get(session_factory, AISuggestedActionORM, AISuggestedActionORM.ticket_id == tid)
    with Grows(P, status="executed", decision_mode="human") as executed, \
         Grows("relayai_ai_approval_latency_seconds_count", outcome="approved") as latency:
        assert client.post(f"/ai/actions/{p.id}/approve", json={"execute": True}, headers=org["h"]).status_code == 200
    assert executed.by == latency.by == 1


def test_a_retried_attempt_is_not_a_failed_run(client, session_factory, org, v2, monkeypatch):  # noqa: F811
    from app.services import ai_workflow_runner

    async def timeout(*_):
        raise TimeoutError
    monkeypatch.setattr(ai_workflow_runner, "run_v2", timeout)
    run_id = start(session_factory, new_ticket(client, org))
    name = "relayai_ai_run_duration_seconds_count"
    with Grows(name, outcome="retry") as retry, Grows(name, outcome="failed") as failed:
        outs = [process(session_factory, run_id) for _ in range(settings.AI_RUN_MAX_ATTEMPTS)]
    assert [bool(o.get("retry_in")) for o in outs] == [True, True, False] and outs[-1]["status"] == "failed"
    assert (retry.by, failed.by) == (2, 1)


@pytest.mark.parametrize("status,code,retryable", [
    (503, "ai_unavailable", True), (500, "ai_unavailable", True), (429, "ai_rate_limited", True),
    (400, "ai_provider_error", False), (403, "ai_provider_error", False), (404, "ai_provider_error", False)])
def test_a_provider_outage_is_retried_but_a_refused_request_is_not(status, code, retryable):
    from google.genai.errors import ClientError, ServerError
    from langchain_google_genai.chat_models import ChatGoogleGenerativeAIError

    from app.ai_engine.errors import run_error_code

    cause = (ServerError if status >= 500 else ClientError)(status, {"error": {"message": "raw text", "status": "X"}})
    assert run_error_code(cause) == (code, retryable)
    try:
        raise ChatGoogleGenerativeAIError("wrapped") from cause
    except ChatGoogleGenerativeAIError as exc:
        assert run_error_code(exc) == (code, retryable)


def test_model_calls_and_tokens_are_counted():
    from ai_fakes import FakeChatClient
    from app.ai_engine.workflow.nodes.grounding import GroundingOutput

    good = GroundingOutput(unsupported_statements=[], answers_question=True)
    usage = {"input_tokens": 70, "output_tokens": 9, "output_token_details": {"reasoning": 4}}
    chat = FakeChatClient([("bad", usage), ("ok", good, usage), TimeoutError()])
    gateway = GeminiGateway(model="m", budget=TokenBudget(10_000), client_factory=lambda *a: chat)

    async def call():
        return await gateway.structured(prompt_id="probe_v1", messages=[], schema=GroundingOutput,
                                        max_output_tokens=10, temperature=0)
    asyncio.run(call())
    with pytest.raises(LLMCallFailed):
        asyncio.run(call())
    calls = {o: value("relayai_ai_llm_calls_total", prompt_id="probe_v1", outcome=o)
             for o in ("ok", "schema_invalid", "ai_timeout")}
    assert calls == {"ok": 1, "schema_invalid": 1, "ai_timeout": 1}
    assert [value("relayai_ai_llm_tokens_total", prompt_id="probe_v1", kind=k) for k in ("input", "output", "thought")] \
        == [140, 18, 8]


def test_no_metric_has_a_customer_or_organization_label(client):
    text = client.get("/metrics").text
    assert "relayai_ai_runs_active" in text and "relayai_http_request_duration_seconds" in text
    labels = {label for m in REGISTRY.collect() if m.name.startswith("relayai_") for s in m.samples for label in s.labels}
    assert labels <= {"status", "trigger", "outcome", "node", "result", "prompt_id", "kind", "grade", "reason",
                      "proposal_type", "code", "decision_mode", "limiter", "le"}


def test_the_backlog_is_measured_every_minute(client, session_factory, org, v2):  # noqa: F811
    first, second = new_ticket(client, org), new_ticket(client, org)
    process(session_factory, start(session_factory, first))
    waiting = start(session_factory, second)

    async def _age(db):
        await db.execute(update(AISuggestedActionORM).values(created_at=utc_now() - timedelta(hours=30)))
        await db.execute(update(AIRunORM).where(AIRunORM.id == waiting).values(created_at=utc_now() - timedelta(seconds=90)))
        await db.commit()
    q(session_factory, _age)
    q(session_factory, ai_run_service.run_maintenance)
    assert value("relayai_ai_queued_runs") == 1 and 89 < value("relayai_ai_oldest_queued_run_seconds") < 120
    assert value("relayai_ai_pending_proposals") == 1 and value("relayai_ai_oldest_pending_proposal_seconds") > 29 * 3600
    assert time.time() - value("relayai_ai_maintenance_last_run_timestamp_seconds") < 30


def test_every_scheduled_and_routed_task_exists():
    """The email polls were scheduled under names no worker knew, so inbound email never ran."""
    import app.background.tasks  # noqa: F401
    from app.background.celery_app import celery_app

    wanted = {e["task"] for e in celery_app.conf.beat_schedule.values()} | set(celery_app.conf.task_routes)
    assert wanted <= set(celery_app.tasks), wanted - set(celery_app.tasks)


# ── Retention ────────────────────────────────────────────────────────────────────────────────

def test_only_the_old_step_journal_is_deleted(client, session_factory, org, v2, monkeypatch):  # noqa: F811
    done, active = new_ticket(client, org), new_ticket(client, org)
    run_id = start(session_factory, done)
    process(session_factory, run_id)
    active_run = start(session_factory, active)
    old = utc_now() - timedelta(days=91)

    async def _seed(db):
        base = {"organization_id": org["organization_id"], "step_name": "load_context", "created_at": old}
        db.add_all([AIStepORM(id="old", ai_run_id=run_id, **base), AIStepORM(id="tool", ai_run_id=run_id, **base),
                    AIStepORM(id="active", ai_run_id=active_run, **base)])
        await db.flush()
        db.add(AIToolCallORM(ai_run_id=run_id, organization_id=org["organization_id"], step_id="tool", tool_name="t",
                             status="completed"))
        await db.commit()
    q(session_factory, _seed)
    before = {s.id for s in get(session_factory, AIStepORM)}

    monkeypatch.setattr(settings, "AI_STEP_RETENTION_DAYS", 0)
    assert q(session_factory, ai_run_service.purge_old_steps) == 0
    monkeypatch.setattr(settings, "AI_STEP_RETENTION_DAYS", 90)
    assert q(session_factory, lambda db: ai_run_service.purge_old_steps(db, batch=1)) == 1
    assert {s.id for s in get(session_factory, AIStepORM)} == before - {"old"}
    assert get(session_factory, AIRunORM, AIRunORM.id == run_id) and get(session_factory, AISuggestedActionORM)


# ── Tracing guard (D14) ──────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("env,variable,allowed,refused", [
    ("production", "LANGSMITH_TRACING", False, True), ("production", "LANGCHAIN_TRACING_V2", False, True),
    ("production", "LANGSMITH_TRACING", True, False), ("development", "LANGSMITH_TRACING", False, False),
    ("production", None, False, False),
])
def test_production_refuses_to_send_prompts_to_langsmith(monkeypatch, env, variable, allowed, refused):
    for name in config.TRACING_VARIABLES:
        monkeypatch.delenv(name, raising=False)
    if variable:
        monkeypatch.setenv(variable, "true")
    conf = type("C", (), {"ENVIRONMENT": env, "AI_ALLOW_EXTERNAL_TRACING": allowed})
    if refused:
        with pytest.raises(RuntimeError, match=variable):
            config.assert_no_external_tracing(conf)
    else:
        config.assert_no_external_tracing(conf)


# ── A real worker: several processes, one exporter, JSON logs, ids through the broker ────────

def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


SEED = """
import asyncio, sys
from app.core import log_context
from app.core.logging_config import configure_logging
from app.db.database import SessionLocal, engine
import app.db.models
from app.models.base import Base
from app.models.org import OrganizationORM, OrganizationSettingsORM
from app.models.ticket import TicketORM
from app.models.ai import AIRunORM
from app.services.ai_run_service import dispatch
from app.background.tasks import ai_maintenance_task

async def main():
    async with engine.begin() as c:
        await c.run_sync(Base.metadata.create_all)
    async with SessionLocal() as db:
        db.add(OrganizationORM(id="O1", name="W", slug="w", status="active")); await db.flush()
        db.add(OrganizationSettingsORM(organization_id="O1", ai_enabled=False))
        for i in range(6):
            db.add(TicketORM(id=f"T{i}", organization_id="O1", title="TITLE-FIXTURE", message="BODY-FIXTURE", status="open",
                             priority="medium", category="general", source="manual", environment="production"))
        await db.flush()
        for i in range(6):
            db.add(AIRunORM(id=f"R{i}", organization_id="O1", ticket_id=f"T{i}", status="queued"))
        await db.commit()
asyncio.run(main())
for i in range(6):
    with log_context.bound(request_id=f"{i:032x}"):
        assert dispatch(f"R{i}")
ai_maintenance_task.delay()
"""


@pytest.mark.skipif(not shutil.which("redis-server"), reason="redis-server is not installed")
def test_a_real_worker_exposes_the_metrics_of_all_its_processes(tmp_path):
    """AI is off for the organization, so the runs end without calling any provider."""
    redis_port, metrics_port = free_port(), free_port()
    (tmp_path / "metrics").mkdir()
    env = {**os.environ, "ENV_FILE": "none", "ENVIRONMENT": "test", "JWT_SECRET": "x" * 40, "PLATFORM_ADMIN_SECRET": "y" * 40,
           "DATABASE_URL": f"sqlite+aiosqlite:///{tmp_path}/w.db", "REDIS_URL": f"redis://127.0.0.1:{redis_port}/0",
           "PROMETHEUS_MULTIPROC_DIR": str(tmp_path / "metrics"), "WORKER_METRICS_PORT": str(metrics_port),
           "GEMINI_API_KEY": "", "PYTHONPATH": str(BACKEND)}
    redis = subprocess.Popen(["redis-server", "--port", str(redis_port), "--bind", "127.0.0.1", "--save", "",
                              "--appendonly", "no", "--dir", str(tmp_path)], stdout=subprocess.DEVNULL)
    log = open(tmp_path / "worker.log", "w")
    worker = None
    try:
        time.sleep(0.5)
        seeded = subprocess.run([sys.executable, "-c", SEED], env=env, cwd=BACKEND, capture_output=True, text=True, timeout=60)
        assert seeded.returncode == 0, seeded.stderr[-2000:]
        worker = subprocess.Popen([sys.executable, "-m", "celery", "-A", "app.background.celery_app", "worker",
                                   "--loglevel=info", "--concurrency=2", "--queues=ai,celery"],
                                  env=env, cwd=BACKEND, stdout=log, stderr=subprocess.STDOUT)
        text, deadline = "", time.monotonic() + 45
        while time.monotonic() < deadline:
            try:
                text = urllib.request.urlopen(f"http://127.0.0.1:{metrics_port}/metrics", timeout=2).read().decode()
            except OSError:
                pass
            if 'relayai_ai_run_duration_seconds_count{outcome="failed"} 6.0' in text and "last_run_timestamp" in text:
                break
            time.sleep(0.3)
        out = (tmp_path / "worker.log").read_text()
        assert 'relayai_ai_run_duration_seconds_count{outcome="failed"} 6.0' in text, out[-3000:]
        assert "relayai_ai_queue_age_seconds_count 6.0" in text
        assert re.search(r"relayai_ai_maintenance_last_run_timestamp_seconds 1\.\d+e\+09", text) and "pid=" not in text
    finally:
        for proc in (worker, redis):
            if proc is not None:
                proc.terminate()
                try:
                    proc.wait(15)
                except subprocess.TimeoutExpired:
                    proc.kill()
        log.close()
    logged = [json.loads(x) for x in (tmp_path / "worker.log").read_text().splitlines() if x.startswith("{")]
    claimed = {x["run_id"]: x for x in logged if x["msg"] == "ai.run.claimed"}
    assert {k: v["request_id"] for k, v in claimed.items()} == {f"R{i}": f"{i:032x}" for i in range(6)}
    assert all(x["task"] == "process_ai_run_task" and x["task_id"] and x["attempt"] == 1 for x in claimed.values())
    assert "FIXTURE" not in (tmp_path / "worker.log").read_text()
