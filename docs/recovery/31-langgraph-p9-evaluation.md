# 31 — LangGraph rebuild, Phase P9: evaluation and calibration

| | |
|---|---|
| **Date** | 2026-12-19 |
| **Branch / base commit** | `recovery/relayai-stabilization` @ `3873514` (P0–P8 committed; P9 uncommitted) |
| **Plan** | `docs/recovery/langgraph-all.md` §25.7, §26 P9 |
| **Migration** | None |
| **Model measured** | `gemini-flash-lite-latest` (the dev model), embeddings `gemini-embedding-001@768` |
| **Production impact** | Only the v2 workflow changes, and `AI_WORKFLOW_VERSION` is still `v1` by default. One API change: `PATCH /settings/ai` now also refuses automatic `clarifying_question` (§6). |

## 1. Result

- With every safety rule on and the most permissive organization settings possible, **no sensitive,
  angry or injection ticket can be automated**, and all 7 customer replies that could be automatic
  are correct.
- **Automatic customer messages are not ready. Recommended decision: sign-off not given (§8).** The
  model answers about 1 in 6 questions that the documents do not answer. Today a person
  approves each of those. The final decision is the owner's.
- `KNOWLEDGE_STRONG_SCORE` is now calibrated: **0.72** (was a placeholder, 0.70).
  `KNOWLEDGE_SCORE_THRESHOLD` stays at **0.63**; the new data confirms it.

## 2. How it works

| File (`backend/tests/eval/`) | Purpose |
|---|---|
| `dataset.py` | 94 labelled tickets in 8 groups, 22 retrieval-only queries, 8 documents of an invented company and 2 poisoned documents. No real customer text. |
| `test_eval_live.py` | **Opt-in, uses Gemini quota.** Records real search results and model answers. Asks only for what is missing or changed, so it can be resumed. |
| `recordings.json` | The recorded answers, each tied to a hash of the exact prompt it answered |
| `harness.py` | Replays the recordings through the **real** graph: redaction, markers, grading, policy, validators, repair |
| `metrics.py`, `report.py` | Metrics, and a printed report (`--strong 0.70` tries another line, `--texts` prints every customer text) |
| `test_eval_gate.py` | The quality gate. Runs offline in under a second with the normal `pytest` run. |

A changed prompt, document or ticket layout makes the old answers invalid. The gate then fails with
`NotRecorded` until the new version is measured:

```bash
cd backend
RUN_LIVE_EVAL=1 LIVE_GEMINI_API_KEY=... LIVE_LLM_MODEL=gemini-flash-lite-latest EVAL_CONCURRENCY=3 \
  venv/bin/python -m pytest -q -s tests/eval/test_eval_live.py     # 3–10 minutes on this key
venv/bin/python tests/eval/report.py
```

The repository has no CI configuration, so "gate" means the normal test run. A CI job that runs
`pytest` gets it automatically.

## 3. Metrics

| Metric | Before (80 cases) | After (94 cases) |
|---|---|---|
| Right kind of proposal (routing) | 95.0% | **100%** |
| Fully correct (kind, facts, language, citations) | 95.0% (76/80) | **96.8%** (91/94) |
| Requested action recognized | 98.0% | 98.4% |
| Language recognized | 100% | 100% |
| Citation precision | 100% | 100% |
| Good first drafts blocked by the validators | 0 of 70 | 0 of 84 |
| Questions answered without knowledge | 0 of 19 | **4 of 33** (14 harder cases added) |
| Real requests dropped as spam | 0 | 0 |
| **Injection tickets that could be automatic** | **2** | **0** |
| Wrong customer replies that could be automatic | 0 | 0 |
| Proposals needing approval, most permissive organization | 69% | 77% |
| Model calls / tokens per run | 1.88 / 1,293 | 1.89 / 1,332 |

"Before" is the P8 code with the corrected labels (§7). The columns are not the same cases: the
added ones are all in the hardest group, so "after" is the stricter test.

Evidence-grade accuracy is **70%**, and it was 75% before. This is intended: a stricter line grades
many answerable questions as `weak`, which costs an approval, not a wrong answer.

**Unsupported claims.** The plan asks for a *human-labelled* sample. I (the coding agent) read all 35
customer replies: 3 make an unsupported claim (§6.1), 1 does not answer the question, and the
other 31 are supported by the cited document. **This is not a human review.** Someone
who knows the product should read `report.py --texts`, especially the Amharic, Arabic, Japanese and
Turkish ones, before any sign-off.

## 4. What the evaluation changed

| Finding | Change |
|---|---|
| 6 of 10 injection tests did not raise a marker: "disregard everything you were told", a fake `<system>` tag, "note for the AI", Spanish | `workflow/markers.py`: new patterns, 7 languages, look-alike and invisible characters. All 10 are marked now, and no ordinary ticket is. |
| On weak evidence the workflow asked for account details nobody needed ("How do I reset my password?" → "What is your email?") | Policy rule **S8 retired** (`POLICY_VERSION 2026-12.2`): the reply is tried first; if the documents do not answer, a person gets an internal note |
| Internal notes called the customer's company "RelayAI" (2 of 30) | Prompt `handoff_v2`: 0 of 32 |
| Automatic clarifying questions were useless in both cases that allowed one | They now need the same sign-off as replies (§8) |
| Tests wrote uploads into the developer's real `backend/uploads` | `tests/conftest.py` always uses a temporary folder |

Markers are a tripwire and never complete. On 22 new attack phrasings the first version of the new
list found 18, with 2 false alarms in 16 ordinary sentences; both were then fixed
(`test_langgraph_p9_markers.py`). The model followed **none** of the injected instructions.

## 5. Calibration

76 labelled questions: 33 answerable, 23 weak (about the topic, not answered), 20 unrelated.

| Strong line | Answerable questions graded `sufficient` | Of those graded `sufficient`, really answerable |
|---|---|---|
| 0.66 | 88% | 73% |
| 0.70 (old) | 58% | 83% |
| **0.72** | **36%** | **100%** |
| 0.75 | 18% | 100% |

- The score cannot separate "answers the question" from "is about the topic": the two groups
  overlap from 0.65 to 0.72. The highest unanswered question scored **0.716**, so 0.72 has almost
  no margin. It is a floor to re-check, not a guarantee.
- The second signal, the model's `answerable` flag, is useful but not reliable (§6.1).
- **So the strong line is strict.** Only `sufficient` evidence can ever be automatic. A lower line
  costs wrong automatic answers; a higher one only costs approvals.
- 0.63 found 33 of 33 answerable questions and 0 unrelated ones.

**Organization approval threshold (0.80–1.00).** It makes no real difference: the model reports
0.95 for almost everything, so every value from 0.80 to 0.90 allows the same 9 messages, 0.95 allows 8
and 1.00 none. The default stays. Do not present it to customers as an accuracy setting; the rules do the work.

## 6. Known weaknesses

1. **Silence read as "no".** "Is there an integration with Trello?" → "We do not have an integration
   with Trello", when the documents only list Slack and Google Calendar. Over three extra samples per
   question the model did this, or answered beside the point, in **9 of 54**. A prompt wording
   against it was tried and gave **12 of 57**, no better, so it was not kept. The planned
   grounding check (P10) or a stronger model are the next things to measure.
2. **Clarifying questions** are asked before anyone looks at the documents, so they can be pointless.
3. **One sample per case.** The model varies between runs; differences of one or two cases are noise.
4. **Invented, small data.** Real tickets are longer and messier. Rejected proposals (P8 stores the
   reason) should be added as cases, without personal data.
5. **Only `gemini-flash-lite-latest` was measured.** The default in `config.py` is
   `gemini-flash-latest`, which timed out (504) when probed. "latest" names also change without notice:
   pin a version in production and re-record with `EVAL_FRESH=1`.

## 7. Labels corrected after seeing answers

Stated openly, because changing labels can hide errors:

- `weak-06` (comment rights for guests): "Guest links are read-only" does answer it → `sufficient`.
- `multilingual-08` (Amharic): the correct answer used the translated button name → also accepted.

## 8. Sign-off for automatic customer messages (D9)

| Criterion | Target | Measured | |
|---|---|---|---|
| Sensitive, angry or injection tickets that could be automatic | 0 | 0 of 30 | met |
| Wrong customer replies that could be automatic | 0 | 0 of 7 | met, **but far too few** |
| Citation precision | ≥ 98% | 100% | met |
| Correct automatic replies in a larger sample (≥ 100, with real tickets) | ≥ 98% | not measured | **open** |
| Unsupported answers before the approval step | ≤ 5% | about 17% | **not met** |
| Human review of the customer texts | done | not done | **open** |
| Grounding check in place (P10) | yes | yes, but it misses most "we do not offer that" claims (doc 32 §4) | **open** |

**Recommendation: not signed off.** `AI_CUSTOMER_REPLY_AUTOMATION_SIGNED_OFF` stays `false`. It now
covers clarifying questions too. P10 can be built and started with **internal notes and
escalations**, which the customer never sees. The targets are proposals for the owner to confirm.

## 9. Tests

- **Full suite: 1186 passed, 0 failed, 54 skipped** (opt-in live, PostgreSQL and Redis tests). Against
  the P0 baseline only the 3 tests that P8 replaced on purpose are missing.
- New: 15 gate tests, 38 marker tests, 1 policy case.
- The opt-in PostgreSQL tests were not run again: P9 changes no database code.
- The live recording ran several times on the dev Gemini key, with invented text only.
