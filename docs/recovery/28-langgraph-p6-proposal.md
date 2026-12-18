# 28 — LangGraph rebuild, Phase P6: proposal generation, validation and repair

| | |
|---|---|
| **Date** | 2026-12-18 |
| **Branch / base commit** | `recovery/relayai-stabilization` @ `b296bf9` (P0–P5 committed; P6 uncommitted) |
| **Plan** | `docs/recovery/langgraph-all.md` §26 P6, §12.6–12.11, §16 |
| **Decisions applied** | D4, D5 (two model calls per run plus at most one repair), D9 — all approved earlier. No new decision. |
| **Migration** | None |
| **Production impact** | None. The v2 graph is still not used by production; that switch is P7. |

With P6, **the v2 graph is complete**. Every node does real work, except the optional grounding check (`verify_grounding`), which is P10 and is never routed to while `grounding_wanted` returns false. A run now goes from the ticket to a finished *outcome*: a status, the proposal draft, the approval decision, the cited evidence and the versions used. It still **writes nothing**: saving the outcome is P7.

---

## 1. What runs, per proposal type

| Planned type (P5 policy) | Prompt | What the model sees | Output schema |
|---|---|---|---|
| `customer_reply` | `reply_v1` (grounded, temperature 0.2) | the ticket, the analysis, the escaped `<document>` blocks | body, cited indices, answerable, evidence conflict, suggests resolution, confidence |
| `clarifying_question` | `clarify_v1` (temperature 0.2) | the ticket, the analysis (incl. the missing items), documents if any | body, asks for, confidence |
| `internal_note`, `escalation` | `handoff_v1` (temperature 0) | the ticket, the analysis, **document titles and scores only**, the policy reasons | summary, up to 5 next steps, team, confidence |
| repair | `repair_v1` (temperature 0) | the same data, the rejected draft (escaped in `<reply>`), the list of problems; the original task is repeated in the system message | the original type's schema |

- Internal notes and escalations now have their own prompt. Before, notes used the customer-facing reply prompt (F-12).
- All prompts use the trust rules from P3: trusted instructions in the system message, everything else escaped data.
- A reply may set "resolved afterwards" (`then_status`) only for `question` / `how_to` requests. For a refund, for example, the model's suggestion is ignored.
- The model's numbers are normalized:
  - a confidence outside 0–1 becomes 0;
  - an unknown team becomes none;
  - cited indices are mapped to chunk ids, and an index that matches no document is kept with an empty chunk id, so that validation catches it.
- An answer that cannot be turned into a draft counts as `schema_invalid`.

## 2. Validation (`workflow/validators.py`, deterministic)

| Code | Severity | Applies to | Rule |
|---|---|---|---|
| `empty_body` | block, repairable | all | no text |
| `too_long` | block, repairable | all | over 3,000 characters (clarifying question: 1,500) |
| `citation_out_of_range` | block, repairable | customer-visible | a cited `[N]` that is not one of the given documents |
| `missing_citation` | block, repairable | reply | evidence was given but nothing is cited |
| `not_answerable` | block | reply | the model said the documents do not answer it |
| `ungrounded_reply` | block | reply | a reply without any evidence (the policy should already prevent this) |
| `prompt_leak` | block | all | distinctive phrases of the system prompt or trust rules |
| `markup_leak` | block | all | `<document>`, `<ticket>`, `<turn>`… tags in the text |
| `secret_pattern` | block | all | anything the P3 redaction recognizes (API keys, tokens, passwords, card numbers) |
| `foreign_email` | **warn** | customer-visible | an email address that does not appear in the conversation |
| `commitment_phrase` | **warn** | customer-visible | "we will refund…", "guaranteed", "you will receive a credit…" |
| `no_draft`, `validator_error` | block | — | no draft, or a validator crashed (fail closed) |

- **Block** stops the draft.
  - If every blocking problem is repairable and no repair has been tried yet, one repair call is made.
  - Otherwise the draft is replaced by the template handoff.
  - Leaks are never repaired.
- **Warn** keeps the draft, but approval rule A3 forces a person to review it.

## 3. Template handoff and outcome

- `downgrade_to_handoff` builds an internal note (an escalation if one was planned) **without any model call and without quoting the customer**. The note contains:
  - the policy reasons, the validation problems and the failed steps;
  - the analysis labels;
  - the titles and scores of the documents found.
- It is used when:
  - the analysis failed;
  - generation or the repair failed;
  - validation still failed after the repair;
  - the draft leaked something.
- **Change to P5:** `ai_policy.decide_approval` now judges the type that was actually drafted. Before, a reply downgraded to a note would still have been judged as a reply. A template escalation still always needs approval (A7).
- `build_outcome` produces:

  | Field | Content |
  |---|---|
  | `status` | `skipped` (not eligible), `no_action` (spam), `proposed` (a model-written draft that passed) or `handoff` (template) |
  | `plan`, `draft`, `approval` | the policy plan, the draft and the approval decision |
  | `evidence_refs` | ids, versions, scores and whether each was cited; **never text** |
  | `context_cursor` | the newest message the run saw, for the P7 staleness check |
  | `versions` | graph, model, policy, and each prompt id |

- `GRAPH_VERSION = "2.0.0-p6"`.

---

## 4. Files

| File | Change |
|---|---|
| `ai_engine/workflow/validators.py` (new) | §2 |
| `ai_engine/workflow/nodes/proposal.py` (new) | the four prompts and schemas, normalization, `generate_proposal`, `validate_proposal`, `repair_proposal`, `downgrade_to_handoff`, `build_outcome` |
| `ai_engine/workflow/nodes/__init__.py` | the P6 nodes replace their placeholders; only `verify_grounding` (P10) is left |
| `ai_engine/workflow/graph.py` | version, docstring |
| `core/ai_policy.py` | `decide_approval` judges the drafted type |
| `tests/test_langgraph_p3_foundation.py` | the placeholder test now covers only `verify_grounding` |

## 5. Tests

New file `backend/tests/test_langgraph_p6_proposal.py`: 34 tests plus 1 opt-in live test.

| Area | What is proven |
|---|---|
| Validators | A clean cited reply passes. A 14-case matrix, one per code, including the warn cases (which still pass). A known email address and uncited notes or questions are fine. A crashing validator and a missing draft fail closed. |
| Normalization | citations mapped to chunk ids (out-of-range kept for validation); resolution only for how-to or questions; bad confidence → 0; over-long text kept to the state limit; team and next steps normalized |
| Prompts | Each type uses its own prompt. Notes never see document *text*, only titles. Customer text is escaped. The template handoff quotes nothing the customer wrote. |
| **Through the real graph** (real ticket and policy ports on the test DB; fake model and knowledge search) | how-to question → cited reply proposal with evidence refs and versions, approval required (no opt-in) · refund → escalation via `handoff_v1`, never `reply_v1` · bad citation → **one** repair → proposed · bad again → template handoff, no second repair, approval judged on the note · leaking draft → handoff without repair · generation timeout → handoff with the error recorded · failed analysis → handoff without a generation call · knowledge outage → model-written internal note · missing information → clarifying question · injection in the ticket → high risk, approval forced, text escaped · closed ticket → skipped, no model call |
| No writes | A full run adds no message, proposal, run or audit row |
| Live (opt-in, `RUN_LIVE_LLM=1`) | `reply_v1` and `handoff_v1` against the real model give valid structured output, and the cited reply passes all validators. **Run once with `gemini-flash-lite-latest` and synthetic text: passed.** |

### 5.1 Full suite vs the P0 baseline

The same command and isolation as the P0 baseline (doc 22 §2) was compared with `comm` against `baselines/22-p0-pytest-baseline.txt`.

| Run | passed | failed | skipped |
|---|---|---|---|
| P0 baseline (`a1ce931`) | 904 | 0 | 50 |
| After P1 / P2 / P3 / P4 / P5 | 918 / 941 / 963 / 988 / 1051 | 0 | 50 / 50 / 50 / 51 / 51 |
| After P6 | **1085** | **0** | 52 (two opt-in live tests, P4 and P6) |

- Baseline tests that no longer pass: **none**.
- New test ids: 183 (P1 14, P2 23, P3 22, P4 26, P5 63, P6 35).
- `backend/uploads` and `backend/.qdrant` have the same sha256 before and after.

---

## 6. What P7 needs

P7 saves the outcome in one transaction, evolves the proposal table and adds the flagged switch from v1 to v2. It needs these decisions:

| ID | Decision | Recommendation |
|---|---|---|
| D2 | Human-in-the-loop | no LangGraph checkpointer; approvals live in the database |
| D6 | Proposal storage | evolve `ai_suggested_actions` in place (new columns; existing status values kept) |
| D7 | Staleness | a proposal is stale when a newer customer message exists, the ticket status changed, or a cited document version was replaced |
| D15 | Migration | v2 next to v1 behind `AI_WORKFLOW_VERSION` (default `v1`) |
| D17 | **Billing (owner decision)** | `completed`, `needs_review` and `no_action` runs are billable; `skipped`, `failed` and `canceled` release the quota reservation |
