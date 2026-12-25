"""Phase P5: the deterministic AI policy (docs/recovery/langgraph-all.md §17, §26 P5;
docs/recovery/27-langgraph-p5-policy.md). Every rule has a named case; the safety properties of
§17.9 are checked exhaustively over a grid of inputs."""
import asyncio
import itertools
import os
import subprocess
import sys
from dataclasses import replace


def upd(model, **kw):
    """replace() for frozen Pydantic models."""
    return model.model_copy(update=kw)
from datetime import datetime
from pathlib import Path

import pytest
from sqlalchemy import select

from ai_fakes import FakeGateway, RecordingJournal
from app.ai_engine.workflow import nodes
from app.ai_engine.workflow.context import WorkflowContext, WorkflowSettings
from app.ai_engine.workflow.journal import instrumented
from app.ai_engine.workflow.state import (
    CustomerSignals, Evidence, Grounding, OrgAIPolicy, ProposalDraft, TicketAnalysis, TicketSnapshot, Turn,
    Validation, ValidationIssue,
)
from app.core import ai_policy as ap
from app.models.audit import AuditLogORM

NOW = datetime(2026, 12, 18, 12, 0, 0)
BACKEND = Path(__file__).resolve().parents[1]


def run(coro):
    return asyncio.run(coro)


def ticket(**kw) -> TicketSnapshot:
    base = dict(ticket_id="T", organization_id="O", environment="production", title="Export", status="open",
                priority="medium", category="general", source="api", customer_id="C", created_at=NOW,
                sla_due_at=None, sla_breached=False,
                turns=(Turn(message_id="m", role="customer", text="How do I export?", created_at=NOW),),
                latest_customer_text="How do I export?", context_cursor="m")
    return TicketSnapshot(**{**base, **kw})


def analysis(**kw) -> TicketAnalysis:
    base = dict(category="technical", intent="export_data", requested_action="how_to", sentiment="neutral",
                urgency="low", language="en", confidence=0.95)
    return TicketAnalysis(**{**base, **kw})


def org(**kw) -> OrgAIPolicy:
    base = dict(policy_version="t", org_status="active", ai_enabled=True, auto_execute_enabled=False,
                approval_threshold=0.85)
    return OrgAIPolicy(**{**base, **kw})


AUTO_ORG = org(auto_execute_enabled=True, auto_allowed_types=frozenset(ap.AUTOMATABLE_TYPES))


def inputs(*, t=None, customer=None, o=None, a="default", e=None, trigger="widget_message") -> ap.PolicyInputs:
    return ap.PolicyInputs(ticket=t or ticket(), customer=customer or CustomerSignals(status="ok"),
                           org=o or org(), analysis=analysis() if a == "default" else a,
                           evidence=e or Evidence(status="sufficient", top_score=0.9), trigger=trigger)


def draft(kind="customer_reply", **kw) -> ProposalDraft:
    base = dict(proposal_type=kind, body="Go to Settings → Data → Export [1].", self_confidence=0.95,
                generated_by="llm")
    return ProposalDraft(**{**base, **kw})


PASSED = Validation(passed=True)


# ── Selection S2–S12 ─────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("name, kw, expected_type, expected_reason", [
    ("S2 spam", dict(a=analysis(is_spam=True, confidence=0.95)), "no_action", "S2:spam"),
    ("S2 unsure spam is not dropped", dict(a=analysis(is_spam=True, confidence=0.5)), "customer_reply", "S7:evidence_sufficient"),
    ("S3 analysis failed", dict(a=None), "internal_note", "S3:analysis_unavailable"),
    ("S4 knowledge down", dict(e=Evidence(status="failed", reason="qdrant_unavailable")), "internal_note", "S4:knowledge_unavailable"),
    ("S5 sensitive", dict(a=analysis(requested_action="refund")), "escalation", "S5:sensitive_action:refund"),
    ("S6 human requested", dict(a=analysis(recommends_human=True)), "escalation", "S6:human_requested"),
    ("S6 angry", dict(a=analysis(sentiment="angry")), "escalation", "S6:angry"),
    ("S6 repeat issue", dict(customer=CustomerSignals(status="ok", reopens_90d=2)), "escalation", "S6:repeat_issue"),
    ("S6 SLA breached", dict(t=ticket(sla_breached=True)), "escalation", "S6:sla_breached"),
    ("S7 sufficient", {}, "customer_reply", "S7:evidence_sufficient"),
    ("S9 weak + missing info (S8 retired in P9)", dict(e=Evidence(status="weak"), a=analysis(missing_information=("order id",))),
     "customer_reply", "S9:evidence_weak"),
    ("S9 weak", dict(e=Evidence(status="weak")), "customer_reply", "S9:evidence_weak"),
    ("S10 none + missing info", dict(e=Evidence(status="none", reason="kb_empty"),
                                     a=analysis(missing_information=("order id",))),
     "clarifying_question", "S10:no_evidence_missing_info"),
    ("S11 none + urgent", dict(e=Evidence(status="none"), a=analysis(urgency="high")), "escalation", "S11:no_evidence_urgent"),
    ("S12 none", dict(e=Evidence(status="none", reason="kb_empty")), "internal_note", "S12:no_evidence:kb_empty"),
])
def test_selection_rules(name, kw, expected_type, expected_reason):
    plan = ap.select_proposal(inputs(**kw))
    assert plan.proposal_type == expected_type, name
    assert plan.reasons[0] == expected_reason and plan.policy_version == ap.POLICY_VERSION


def test_selection_precedence():
    # Spam before everything; sensitive before human signals; human signals before evidence.
    assert ap.select_proposal(inputs(a=analysis(is_spam=True, confidence=0.99, requested_action="refund"))).proposal_type == "no_action"
    assert ap.select_proposal(inputs(a=analysis(requested_action="legal", sentiment="angry"))).reasons[0].startswith("S5")
    assert ap.select_proposal(inputs(a=analysis(recommends_human=True), e=Evidence(status="sufficient"))).proposal_type == "escalation"
    # Knowledge failure beats sensitive: without knowledge the run cannot judge, a person takes over.
    assert ap.select_proposal(inputs(a=analysis(requested_action="refund"), e=Evidence(status="failed"))).reasons[0] == "S4:knowledge_unavailable"


# ── Risk R1–R7 ───────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("kw, level, code", [
    (dict(t=ticket(injection_markers=("pattern_0",))), "high", "R1:injection_markers"),
    (dict(e=Evidence(status="sufficient", injection_markers=("action:resolve_ticket",))), "high", "R1:injection_markers"),
    (dict(a=analysis(requested_action="data_request")), "high", "R2:sensitive_action:data_request"),
    (dict(customer=CustomerSignals(status="ok", identity_verified=False), a=analysis(category="account")), "high", "R3:unverified_identity"),
    (dict(a=analysis(category="billing")), "medium", "R4:category:billing"),
    (dict(a=None), "medium", "R4:category:unknown"),
    (dict(a=analysis(sentiment="frustrated")), "medium", "R5:sentiment:frustrated"),
    (dict(e=Evidence(status="weak")), "medium", "R6:weak_evidence"),
    ({}, "low", None),
])
def test_risk_floors(kw, level, code):
    risk, reasons = ap.risk_level(inputs(**kw))
    assert risk == level and (code in reasons if code else reasons == ())


def test_unverified_identity_alone_is_not_risky():
    risk, _ = ap.risk_level(inputs(customer=CustomerSignals(status="ok", identity_verified=False)))
    assert risk == "low"


def test_evidence_conflict_in_the_draft_raises_risk():
    risk, reasons = ap.risk_level(inputs(), draft(evidence_conflict=True))
    assert risk == "medium" and "R6:evidence_conflict" in reasons


# ── Approval A1–A7 and confidence ────────────────────────────────────────────────────────────

def approval(i=None, kind="customer_reply", d="default", v=PASSED, g=None, grounding_check=False):
    i = i or inputs(o=AUTO_ORG)
    plan = upd(ap.select_proposal(i), proposal_type=kind)
    return ap.decide_approval(i, plan, draft(kind) if d == "default" else d, v, g, grounding_check=grounding_check)


def test_clean_proposal_of_an_opted_in_organization_needs_no_approval():
    decision = approval()
    assert decision.approval_required is False and decision.reasons == () and decision.confidence == 0.95


@pytest.mark.parametrize("name, kw, reason", [
    ("A1 not opted in", dict(i=inputs()), "A1:not_automated"),
    ("A1 type not allowed", dict(i=inputs(o=upd(AUTO_ORG, auto_allowed_types=frozenset({"internal_note"})))), "A1:not_automated"),
    ("A2 medium risk", dict(i=inputs(o=AUTO_ORG, a=analysis(category="billing"))), "A2:risk_medium"),
    ("A3 warning", dict(v=Validation(passed=True, issues=(ValidationIssue(code="commitment_phrase", severity="warn"),))),
     "A3:warning:commitment_phrase"),
    ("A4 low confidence", dict(d=draft(self_confidence=0.5)), "A4:low_confidence"),
    ("A5 conflict", dict(d=draft(evidence_conflict=True)), "A5:evidence_conflict"),
    ("A6 grounding unverified", dict(grounding_check=True), "A6:grounding_unverified"),
    ("A6 grounding failed", dict(grounding_check=True, g=Grounding(supported=False, unsupported_claims=1)), "A6:grounding_unverified"),
    ("A7 template escalation", dict(kind="escalation", d=draft("escalation", generated_by="template")), "A7:template_escalation"),
    ("validation failed", dict(v=Validation(passed=False)), "validation_failed"),
])
def test_approval_rules(name, kw, reason):
    decision = approval(**kw)
    assert decision.approval_required is True and reason in decision.reasons, (name, decision.reasons)


def test_grounding_passes_when_supported_and_no_action_needs_nothing():
    assert approval(grounding_check=True, g=Grounding(supported=True)).approval_required is False
    i = inputs(a=analysis(is_spam=True, confidence=0.99))
    spam = ap.decide_approval(i, ap.select_proposal(i), None, None, None)
    assert spam.approval_required is False and spam.reasons == ("no_action",)


def test_composite_confidence_is_the_minimum_of_signals():
    i = inputs(o=AUTO_ORG, a=analysis(confidence=0.9), e=Evidence(status="weak"))
    reply = ap.select_proposal(i)
    assert ap.composite_confidence(i, reply, draft(self_confidence=0.99)) == 0.6       # weak evidence caps it
    assert ap.composite_confidence(i, upd(reply, proposal_type="clarifying_question"),
                                   draft("clarifying_question", self_confidence=0.8)) == 0.8
    assert ap.composite_confidence(i, reply, None) == 0.0
    assert ap.composite_confidence(inputs(a=None), reply, draft()) == 0.0


# ── Automatic execution (re-checked at execution time) ──────────────────────────────────────

FACTS = ap.ExecutionFacts(proposal_type="internal_note", proposal_status="pending", approval_required=False,
                          risk_level="low", evidence_status="sufficient", requested_action="how_to")
ALLOW = dict(kill_switch_on=True, customer_reply_signed_off=True, max_auto_actions_per_ticket_per_day=3)


@pytest.mark.parametrize("facts_kw, org_policy, allow_kw, reason", [
    ({}, AUTO_ORG, dict(kill_switch_on=False), "platform_disabled"),
    ({}, upd(AUTO_ORG, org_status="suspended"), {}, "org_inactive"),
    ({}, upd(AUTO_ORG, ai_enabled=False), {}, "ai_disabled"),
    ({}, org(), {}, "not_opted_in"),
    (dict(proposal_type="customer_reply"), AUTO_ORG, dict(customer_reply_signed_off=False), "customer_reply_not_signed_off"),
    (dict(proposal_type="clarifying_question"), AUTO_ORG, dict(customer_reply_signed_off=False), "clarifying_question_not_signed_off"),
    (dict(proposal_status="stale"), AUTO_ORG, {}, "not_pending"),
    (dict(approval_required=True), AUTO_ORG, {}, "approval_required"),
    (dict(requested_action="refund"), AUTO_ORG, {}, "sensitive_action"),
    (dict(risk_level="medium"), AUTO_ORG, {}, "risk_not_low"),
    (dict(proposal_type="customer_reply", evidence_status="weak"), AUTO_ORG, {}, "evidence_not_sufficient"),
    (dict(proposal_type="customer_reply"), AUTO_ORG, {}, "grounding_unverified"),
    (dict(proposal_type="clarifying_question"), AUTO_ORG, {}, "grounding_unverified"),
    (dict(confidence=0.5), AUTO_ORG, {}, "low_confidence"),
    (dict(auto_actions_on_ticket_today=3), AUTO_ORG, {}, "ticket_auto_cap"),
])
def test_auto_execution_refusals(facts_kw, org_policy, allow_kw, reason):
    allowed, why = ap.may_auto_execute(replace(FACTS, **facts_kw), org_policy, **{**ALLOW, **allow_kw})
    assert (allowed, why) == (False, reason)


def test_auto_execution_allowed_and_resolve_after_reply():
    assert ap.may_auto_execute(FACTS, AUTO_ORG, **ALLOW) == (True, None)
    resolving = replace(FACTS, proposal_type="customer_reply", then_status="resolved", grounded=True)
    assert ap.may_auto_execute(resolving, upd(AUTO_ORG, auto_resolve_after_reply=True), **ALLOW) == (True, None)
    # Not allowed to resolve: the reply still goes out (2026-12-25); only the resolve is skipped.
    assert ap.may_auto_execute(resolving, AUTO_ORG, **ALLOW) == (True, None)
    assert ap.may_auto_resolve(resolving, upd(AUTO_ORG, auto_resolve_after_reply=True))
    assert not ap.may_auto_resolve(resolving, AUTO_ORG)
    assert not ap.may_auto_resolve(replace(resolving, requested_action="other"), upd(AUTO_ORG, auto_resolve_after_reply=True))


# ── Properties (§17.9), checked over every combination in a grid ─────────────────────────────

GRID = list(itertools.product(
    ("billing", "technical", "account", "general", "unknown"),          # category
    ("question", "how_to", "refund", "account_change", "other"),        # requested action
    ("neutral", "frustrated", "angry", "unknown"),                      # sentiment
    (False, True),                                                      # recommends human
    ("sufficient", "weak", "none", "failed"),                           # evidence
    (False, True),                                                      # identity unverified
))


def _grid_inputs(category, action, sentiment, human, evidence, unverified, *, markers=(), o=AUTO_ORG):
    return inputs(o=o, a=analysis(category=category, requested_action=action, sentiment=sentiment, recommends_human=human),
                  e=Evidence(status=evidence, injection_markers=markers),
                  customer=CustomerSignals(status="ok", identity_verified=False if unverified else None))


def _decide(i):
    plan = ap.select_proposal(i)
    d = None if plan.proposal_type == "no_action" else draft(plan.proposal_type)
    return plan, ap.decide_approval(i, plan, d, PASSED, None)


def test_property_markers_never_lower_risk_or_remove_approval():
    for combo in GRID:
        clean_plan, clean = _decide(_grid_inputs(*combo))
        marked_plan, marked = _decide(_grid_inputs(*combo, markers=("pattern_0",)))
        assert marked_plan.risk_level == "high"
        assert ap._RISK_ORDER[marked_plan.risk_level] >= ap._RISK_ORDER[clean_plan.risk_level]
        if marked_plan.proposal_type != "no_action":
            assert marked.approval_required is True, combo


def test_property_sensitive_human_and_weak_evidence_are_never_automatic():
    for combo in GRID:
        category, action, sentiment, human, evidence, unverified = combo
        plan, decision = _decide(_grid_inputs(*combo))
        automatic = not decision.approval_required and plan.proposal_type != "no_action"
        if action in ap.SENSITIVE_ACTIONS:
            assert not automatic, combo                                 # never, whatever else holds
            assert plan.proposal_type == ("internal_note" if evidence == "failed" else "escalation"), combo
        if human:
            assert not (automatic and plan.proposal_type in ap.CUSTOMER_VISIBLE), combo
        if evidence in ("weak", "none", "failed"):
            assert not (automatic and plan.proposal_type == "customer_reply"), combo


def test_property_no_opt_in_means_approval_always():
    for combo in GRID:
        plan, decision = _decide(_grid_inputs(*combo, o=org()))
        assert decision.approval_required or plan.proposal_type == "no_action", combo


def test_property_identical_inputs_give_identical_outputs():
    for combo in GRID[::17]:
        assert _decide(_grid_inputs(*combo)) == _decide(_grid_inputs(*combo))


def test_policy_module_is_pure():
    env = {**os.environ, "ENV_FILE": "none", "DATABASE_URL": "sqlite+aiosqlite:///:memory:",
           "JWT_SECRET": "test-jwt-secret-at-least-32-characters-long"}
    code = ("import sys, app.core.ai_policy; print(sorted({m.split('.')[0] + '.' + m.split('.')[1] for m in sys.modules "
            "if m.startswith(('app.db', 'app.services', 'app.models', 'app.api')) or m == 'sqlalchemy'}))")
    out = subprocess.run([sys.executable, "-c", code], cwd=BACKEND, env=env, capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr[-1500:]
    assert out.stdout.strip().splitlines()[-1] == "[]"


# ── Settings API ─────────────────────────────────────────────────────────────────────────────

PW = "Password123!"


def owner(client):
    r = client.post("/organizations", json={"org_name": "Policy Co", "admin_email": "owner@policy.example.com",
                                            "admin_name": "Owner", "password": PW})
    assert r.status_code == 201, r.text
    body = r.json()
    body["h"] = {"Authorization": f"Bearer {body['access_token']}"}
    return body


def test_ai_settings_expose_policy_defaults(client):
    o = owner(client)
    body = client.get("/settings/ai", headers=o["h"]).json()
    # On by default (owner decision 2026-12-25).
    assert body == {"auto_execution_available": True, "ai_enabled": True, "auto_resolve_enabled": True, "human_approval_threshold": "0.70",
                    "auto_allowed_types": ["customer_reply"], "auto_resolve_after_reply": False,
                    "auto_trigger_channels": ["widget", "api"], "proposal_ttl_hours": 72}


def test_ai_policy_settings_are_validated_and_audited(client, session_factory, monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "AI_CUSTOMER_REPLY_AUTOMATION_SIGNED_OFF", False)   # sign-off withdrawn
    o = owner(client)
    ok = client.patch("/settings/ai", headers=o["h"], json={
        "auto_resolve_enabled": True, "auto_allowed_types": ["internal_note", "escalation", "internal_note"],
        "proposal_ttl_hours": 48})
    assert ok.status_code == 200, ok.text
    assert ok.json()["auto_allowed_types"] == ["internal_note", "escalation"] and ok.json()["proposal_ttl_hours"] == 48

    for bad, code in (({"auto_allowed_types": ["delete_everything"]}, "invalid_ai_policy"),
                      ({"auto_trigger_channels": ["sms"]}, "invalid_ai_policy"),
                      ({"proposal_ttl_hours": 0}, "invalid_ai_policy"),
                      ({"auto_allowed_types": ["clarifying_question"]}, "auto_type_not_available"),
                      ({"auto_allowed_types": ["customer_reply"]}, "auto_type_not_available")):
        r = client.patch("/settings/ai", headers=o["h"], json=bad)
        assert r.status_code == 422 and r.json()["detail"]["code"] == code, (bad, r.text)
    assert client.get("/settings/ai", headers=o["h"]).json()["auto_allowed_types"] == ["internal_note", "escalation"]

    async def _audit(db):
        rows = (await db.execute(select(AuditLogORM).where(
            AuditLogORM.organization_id == o["organization_id"], AuditLogORM.action == "ai_settings_update"))).scalars().all()
        return [row.metadata_json["changes"] for row in rows]

    async def _go():
        async with session_factory() as db:
            return await _audit(db)
    [changes] = asyncio.run(_go())
    assert changes["auto_allowed_types"] == {"from": ["customer_reply"], "to": ["internal_note", "escalation"]}
    # Automatic mode is on by default, so switching it on is no change.
    assert "auto_resolve_enabled" not in changes and changes["proposal_ttl_hours"]["to"] == 48


@pytest.mark.parametrize("stored, expected", [
    (None, ["customer_reply"]), ({"ai_policy": {}}, ["customer_reply"]),        # never chose: the default
    ({"ai_policy": {"auto_allowed_types": []}}, []),                             # chose nothing: nothing
    ({"ai_policy": {"auto_allowed_types": ["internal_note", "delete_everything"]}}, ["internal_note"]),
    ({"ai_policy": {"auto_allowed_types": "customer_reply"}}, []),               # unreadable: nothing, not the default
])
def test_stored_automatic_types_never_fall_back_to_something_looser(stored, expected):
    from app.core.ai_policy import stored_policy

    assert stored_policy(stored).auto_allowed_types == expected


def test_customer_reply_automation_after_sign_off(client, monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "AI_CUSTOMER_REPLY_AUTOMATION_SIGNED_OFF", True)
    o = owner(client)
    r = client.patch("/settings/ai", headers=o["h"], json={"auto_allowed_types": ["customer_reply"]})
    assert r.status_code == 200 and r.json()["auto_allowed_types"] == ["customer_reply"]


def test_policy_port_reads_the_settings_and_the_version(client, session_factory):
    from app.services.ai_workflow_ports import DbPolicyConfigPort

    o = owner(client)
    client.patch("/settings/ai", headers=o["h"], json={"auto_resolve_enabled": True, "auto_resolve_after_reply": True,
                                                       "auto_allowed_types": ["internal_note"]})
    policy = asyncio.run(DbPolicyConfigPort(session_factory).load(organization_id=o["organization_id"]))
    assert policy.policy_version == ap.POLICY_VERSION and policy.auto_execute_enabled is True
    assert policy.auto_allowed_types == frozenset({"internal_note"}) and policy.auto_resolve_after_reply is True


# ── Through the real graph ───────────────────────────────────────────────────────────────────

def test_spam_ticket_reaches_a_no_action_outcome_through_the_real_policy_nodes(client, session_factory, monkeypatch):
    from app.ai_engine.workflow.graph import build_workflow, run_config
    from app.ai_engine.workflow.nodes.analyze import AnalysisOutput
    from app.services.ai_workflow_ports import DbPolicyConfigPort, DbTicketContextPort
    from app.services.rag_service import SearchOutcome

    captured = []

    @instrumented("build_outcome")
    async def build_outcome(state, runtime):                          # P6 implements the real one
        captured.append(dict(state))
        return {"outcome": {"status": "no_action", "eligibility": state["eligibility"], "plan": state["plan"],
                            "draft": None, "approval": state["approval"], "evidence_refs": [],
                            "context_cursor": state["ticket"].context_cursor, "versions": {}}}
    monkeypatch.setattr(nodes, "build_outcome", build_outcome)

    class Retrieval:
        async def search(self, **kw):
            return SearchOutcome([], 0)

    o = owner(client)
    t = client.post("/tickets", json={"title": "WIN A PRIZE", "message": "Click here to claim"}, headers=o["h"]).json()
    spam = AnalysisOutput(category="general", intent="spam", requested_action="other", sentiment="neutral",
                          urgency="low", language="en", is_spam=True, confidence=0.97)
    journal = RecordingJournal()
    ctx = WorkflowContext(run_id="AIR-1", organization_id=o["organization_id"], environment="production", attempt=1,
                          tickets=DbTicketContextPort(session_factory), policies=DbPolicyConfigPort(session_factory),
                          retrieval=Retrieval(), llm=FakeGateway({"analysis_v1": spam}), journal=journal,
                          settings=WorkflowSettings(graph_version="t", prompt_versions={}, model="m"),
                          now=datetime.utcnow)
    out = run(build_workflow().ainvoke(
        {"run_id": "AIR-1", "organization_id": o["organization_id"], "environment": "production",
         "ticket_id": t["id"], "trigger": "manual", "attempt": 1}, config=run_config("AIR-1"), context=ctx))

    assert out["outcome"]["plan"].proposal_type == "no_action" and out["outcome"]["plan"].reasons[0] == "S2:spam"
    assert out["outcome"]["approval"].reasons == ("no_action",)
    steps = {s["node"]: s for s in journal.steps}
    assert steps["apply_policy"]["summary"]["proposal_type"] == "no_action"
    assert "S2:spam" in steps["apply_policy"]["summary"]["reasons"]
    assert steps["decide_approval"]["summary"]["approval_required"] is False
