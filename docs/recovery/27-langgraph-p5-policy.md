# 27 — LangGraph rebuild, Phase P5: deterministic AI policy

| | |
|---|---|
| **Date** | 2026-12-18 |
| **Branch / base commit** | `recovery/relayai-stabilization` @ `5090bdd` (P0–P4 committed; P5 uncommitted) |
| **Plan** | `docs/recovery/langgraph-all.md` §26 P5, §17 |
| **Decisions applied** | D4 (deterministic routing; LLM signals only add caution) and D9 (automatic execution off by default, opt-in, never for sensitive requests), approved with the P5 go-ahead on 2026-12-18 |
| **Migration** | None. The new organization settings use the existing `organization_settings.settings` JSON column. |
| **Production impact** | Only `GET` / `PATCH /settings/ai`, which gain fields additively. The workflow is still not used by production. |

P5 adds the single place that decides what an AI run may propose and what needs a person: **`app/core/ai_policy.py`**. Like the other `core/*_policy.py` modules, it is pure Python: no I/O, no clock, no randomness, and no import of the database, services, models or API (a test proves this in a fresh process). Every decision carries machine reason codes and `POLICY_VERSION = "2026-12.1"`.

---

## 1. The rules

### 1.1 Proposal type (`select_proposal`, first match wins)

Rule S1 (not eligible) is handled before this, by `ai_policy.eligibility` and the graph's routing.

| # | Condition | Proposal | Reason code |
|---|---|---|---|
| S2 | spam with analysis confidence ≥ 0.9 | `no_action` | `S2:spam` |
| S3 | the analysis failed | `internal_note` | `S3:analysis_unavailable` |
| S4 | the knowledge search failed | `internal_note` | `S4:knowledge_unavailable` |
| S5 | requested action is sensitive (refund, cancellation, account change, data request, security report, legal) | `escalation` | `S5:sensitive_action:<x>` |
| S6 | the model recommends a person, **or** the customer is angry, **or** ≥ 2 reopens / escalations in 90 days, **or** the SLA is breached | `escalation` | `S6:human_requested` / `angry` / `repeat_issue` / `sla_breached` |
| S7 | sufficient evidence | `customer_reply` | `S7:evidence_sufficient` |
| ~~S8~~ | **Retired in P9 (doc 31 §4).** Was: weak evidence and information missing → `clarifying_question` | — | — |
| S9 | weak evidence | `customer_reply` (always reviewed: risk ≥ medium) | `S9:evidence_weak` |
| S10 | no evidence and information missing | `clarifying_question` | `S10:no_evidence_missing_info` |
| S11 | no evidence and high urgency | `escalation` | `S11:no_evidence_urgent` |
| S12 | no evidence | `internal_note` | `S12:no_evidence:<reason>` |

### 1.2 Risk (`risk_level`): floors, the highest wins

All matching rules are listed in the reasons.

| # | Rule | Floor |
|---|---|---|
| R1 | injection markers in the customer's text **or** in the used documents | high |
| R2 | sensitive requested action | high |
| R3 | identity not verified (widget) **and** the request concerns the account or personal data | high |
| R4 | category billing, account or unknown (also when the analysis failed) | medium |
| R5 | sentiment angry, frustrated or unknown | medium |
| R6 | weak evidence, or the draft reports conflicting documents | medium |
| R7 | otherwise | low |

### 1.3 Approval (`decide_approval`): required if any holds

| # | Rule |
|---|---|
| A1 | The organization has not opted in, or this proposal type is not in its `auto_allowed_types`. **This is the default, so everything is reviewed.** |
| A2 | risk ≥ medium |
| A3 | a validation warning (e.g. a commitment phrase, a foreign email address) |
| A4 | composite confidence < the organization's threshold (0.80–1.00) |
| A5 | the draft reports conflicting documents |
| A6 | customer-visible proposal and the grounding check is on but did not pass (`AI_GROUNDING_CHECK`, P10) |
| A7 | an escalation built from a template (the model was unavailable) |
| — | validation did not pass (should not reach approval: such drafts are downgraded, P6) |

`no_action` needs no approval: nothing would be executed.

**Composite confidence** is the minimum of three signals: the analysis confidence, the draft's own confidence, and, for customer replies, an evidence factor (sufficient 1.0, weak 0.6, none or failed 0.0). Weak evidence therefore never reaches the 0.80 minimum threshold, and the model's self-confidence alone never opens the gate.

### 1.4 Automatic execution (`may_auto_execute`), re-checked when the command runs (P10)

The check refuses with a reason code at the first rule that fails:
- `platform_disabled`: the kill switch is off;
- `org_inactive` or `ai_disabled`;
- `not_opted_in`;
- `customer_reply_not_signed_off` and, since P9, `clarifying_question_not_signed_off`: automatic customer messages need the P9 sign-off (doc 31 §8: not given);
- `not_pending`: the proposal is stale, expired or decided;
- `approval_required`;
- `sensitive_action`;
- `risk_not_low`;
- `evidence_not_sufficient`: customer replies only;
- `resolve_not_allowed`: resolving needs `auto_resolve_after_reply` and a question or how-to request;
- `ticket_auto_cap`: per-ticket daily cap.

Otherwise automatic execution is allowed.

---

## 2. Settings

### 2.1 Organization (`GET` / `PATCH /settings/ai`)

| Field | Storage | Default | Validation |
|---|---|---|---|
| `ai_enabled` | column (existing) | true | — |
| `auto_resolve_enabled` | column (existing) | false | the organization's **opt-in to automatic execution** (D9) |
| `human_approval_threshold` | column (existing) | "0.85" | 0.80–1.00 (P1) |
| `auto_allowed_types` | `settings["ai_policy"]` | `[]` | subset of `internal_note`, `escalation`, `clarifying_question`, `customer_reply`; duplicates removed. **`customer_reply` is refused (`422 auto_type_not_available`) until the platform setting `AI_CUSTOMER_REPLY_AUTOMATION_SIGNED_OFF` is on (after P9).** |
| `auto_resolve_after_reply` | same | false | — |
| `auto_trigger_channels` | same | `["widget"]` | subset of `widget`, `api`, `email` (used from P11, D12) |
| `proposal_ttl_hours` | same | 72 | 1–720 |

- Invalid input gets `422 invalid_ai_policy` with per-field errors, and nothing is saved.
- Every changed field (columns and policy alike) is written to the existing `ai_settings_update` audit row as `from → to`.
- Invalid values stored before this phase are read field by field and fall back to their default, never to something looser. The workflow's policy port does the same.

### 2.2 Platform (`core/config.py`)

| Setting | Default | Meaning |
|---|---|---|
| `AI_AUTO_EXECUTION_ENABLED` | **false** | kill switch for all automatic execution (P10) |
| `AI_CUSTOMER_REPLY_AUTOMATION_SIGNED_OFF` | **false** | allows organizations to automate customer replies (after P9) |
| `AI_MAX_AUTO_ACTIONS_PER_TICKET_PER_DAY` | 3 | `ticket_auto_cap` |
| `AI_GROUNDING_CHECK` | false | rule A6 (P10) |

---

## 3. Workflow changes

| File | Change |
|---|---|
| `core/ai_policy.py` (new) | Everything in §1, `OrgAIPolicySettings`, `PolicyInputs`, `ExecutionFacts`, `POLICY_VERSION` |
| `workflow/nodes/policy.py` (new) | `apply_policy` writes `plan`; `decide_approval` writes `approval`. Both are thin wrappers; reasons and versions are written to the journal. |
| `workflow/nodes/context_nodes.py` | `decide_eligibility` delegates to `ai_policy.eligibility`, so there is one source of truth |
| `workflow/state.py` | `OrgAIPolicy.auto_resolve_after_reply` |
| `workflow/context.py` | `WorkflowSettings.grounding_check`, from `AI_GROUNDING_CHECK` |
| `workflow/journal.py` | Journal summaries accept rule ids with capitals (`S7:evidence_sufficient`); still no spaces or sentences |
| `services/ai_workflow_ports.py` | The policy port reports `POLICY_VERSION` and `auto_resolve_after_reply` |
| `workflow/graph.py` | `GRAPH_VERSION = "2.0.0-p5"` |

Still placeholders until P6: `generate_proposal`, `validate_proposal`, `repair_proposal`, `downgrade_to_handoff`, `build_outcome` (and `verify_grounding` until P10).

---

## 4. Tests

New file `backend/tests/test_langgraph_p5_policy.py`: 63 tests.

| Area | What is proven |
|---|---|
| Selection | One named case per rule S2–S12 (incl. "unsure spam is not dropped"); precedence (spam first, sensitive before human signals, human signals before evidence, knowledge failure before sensitive) |
| Risk | R1 from the ticket and from documents, R2, R3 (and that an unverified identity alone is not risky), R4 incl. a failed analysis, R5, R6 incl. a draft conflict, R7 |
| Approval | A clean proposal of an opted-in organization needs none. One named case per A1–A7 plus a failed validation. Grounding passes when supported. `no_action` needs nothing. |
| Confidence | The minimum of the signals; weak evidence caps it at 0.6; no draft or no analysis → 0 |
| Automatic execution | Each of the 12 refusal codes; allowed, incl. reply + resolve when opted in |
| **Properties**, checked over every combination of a 1,600-point grid of category × action × sentiment × human flag × evidence × identity | (1) markers always make the risk high and never remove approval; (2) sensitive requests are **never** automatic and always escalate (or become an internal note when knowledge failed); (3) a "needs a person" analysis never yields an automatic customer-visible proposal; (4) weak, none or failed evidence never yields an automatic customer reply; (5) without opt-in, approval is always required; (6) identical inputs give identical outputs |
| Purity | Importing `app.core.ai_policy` loads nothing from `app.db`, `app.services`, `app.models`, `app.api` or SQLAlchemy |
| Settings API | Defaults; validated and de-duplicated policy fields; `invalid_ai_policy` and `auto_type_not_available` refusals with nothing saved; audited `from → to`; customer replies allowed only after sign-off; the policy port reads the fields and the version |
| Real graph | A spam ticket goes through the real load, eligibility, analysis, retrieval, **policy and approval nodes** to a `no_action` outcome, with the reason codes in the journal |

### 4.1 Full suite vs the P0 baseline

The same command and isolation as the P0 baseline (doc 22 §2) was compared with `comm` against `baselines/22-p0-pytest-baseline.txt`.

| Run | passed | failed | skipped |
|---|---|---|---|
| P0 baseline (`a1ce931`) | 904 | 0 | 50 |
| After P1 / P2 / P3 / P4 | 918 / 941 / 963 / 988 | 0 | 50 / 50 / 50 / 51 |
| After P5 | **1051** | **0** | 51 |

- Baseline tests that no longer pass: **none**.
- New test ids: 148 (P1 14, P2 23, P3 22, P4 26, P5 63).
- `backend/uploads` and `backend/.qdrant` have the same sha256 before and after.

---

## 5. Notes for P6

- Generation should follow `plan.proposal_type`. `decide_approval` already accounts for the draft's `evidence_conflict`, `self_confidence` and `generated_by`.
- The validators (P6) produce `block` issues (the draft is dropped or repaired) and `warn` issues (A3: approval forced).
- `downgrade_to_handoff` must set `generated_by="template"`, so that A7 applies to template escalations.
