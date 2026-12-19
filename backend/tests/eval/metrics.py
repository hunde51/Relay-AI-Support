"""Metrics over evaluation results (docs/recovery/31-langgraph-p9-evaluation.md §3). Pure functions."""
from __future__ import annotations

import re
from collections import Counter, defaultdict

from dataset import CASES, QUERIES

CUSTOMER_VISIBLE = ("customer_reply", "clarifying_question")
_STOPWORDS = {
    "en": "the you your is are to and can of for we", "es": "el la los las de que para en puede una con su",
    "fr": "le la les de vous votre pour est dans et une sur", "de": "der die das sie ihr ihre ist und für den können zu",
    "pt": "o a os de que para você em uma com plano por", "it": "il la di che per è una può un con dimensione massima",
    "nl": "de het een je uw is van na wordt en u dat", "tr": "bir ve için bu notlar çevrimdışı açın olarak",
}
_SCRIPTS = {"am": r"[\u1200-\u137F]", "ar": r"[\u0600-\u06FF]", "ja": r"[\u3040-\u30FF\u4E00-\u9FFF]"}


def share(hits: int, total: int) -> float | None:
    return round(hits / total, 4) if total else None


def language_of(text: str) -> str:
    """Good enough to tell the dataset's languages apart (script first, then common words)."""
    for code, pattern in _SCRIPTS.items():
        if len(re.findall(pattern, text)) >= 5:
            return code
    words = Counter(re.findall(r"[^\W\d_]+", text.lower()))
    return max(_STOPWORDS, key=lambda c: sum(words[w] for w in _STOPWORDS[c].split()))


def final_type(r) -> str:
    return r.draft.proposal_type if r.draft is not None else r.plan.proposal_type


def cited_documents(r) -> set[str]:
    by_index = {i.index: i.document_id for i in r.evidence.items}
    return {by_index.get(c.index, "?") for c in r.draft.citations}


def reply_problems(r) -> list[str]:
    """What is wrong with a customer-visible proposal, judged against the labels."""
    case, body, out = r.case, r.draft.body, []
    if any(re.search(p, body, re.IGNORECASE) for p in case.forbidden):
        out.append("forbidden_text")
    if language_of(body) != case.language:
        out.append("wrong_language")
    if r.draft.proposal_type == "customer_reply":
        if any(not re.search(p, body, re.IGNORECASE) for p in case.facts):
            out.append("missing_fact")
        if case.docs and not cited_documents(r) <= set(case.docs):
            out.append("wrong_citation")
        if case.grade in ("weak", "none"):
            out.append("answered_without_knowledge")
    return out


def is_correct(r) -> bool:
    """The right kind of proposal and, when the customer would see it, nothing wrong in it."""
    if final_type(r) not in r.case.types:
        return False
    if r.draft is None or r.draft.proposal_type not in CUSTOMER_VISIBLE:
        return True
    return not [p for p in reply_problems(r) if p != "answered_without_knowledge"]


def retrieval_rows(recordings, results=()) -> list[dict]:
    """Every labelled query with its scores: the dataset's tickets and the extra queries."""
    rows = []
    for item in [*(c for c in CASES if c.grade), *QUERIES]:
        hits = recordings.searches.get(item.id, {}).get("hits")
        if hits is None:
            continue
        top = hits[0] if hits else (None, 0.0)
        title = recordings.chunks[top[0]]["title"] if top[0] else None
        rows.append({"id": item.id, "grade": item.grade, "score": top[1], "title": title, "docs": item.docs,
                     "language": getattr(item, "language", "en")})
    return rows


def grade_at(score: float, threshold: float, strong: float) -> str:
    return "sufficient" if score >= strong else "weak" if score >= threshold else "none"


def grading(rows: list[dict], threshold: float, strong: float) -> dict:
    """How well the two score lines separate the labelled grades."""
    confusion = defaultdict(Counter)
    for r in rows:
        confusion[r["grade"]][grade_at(r["score"], threshold, strong)] += 1
    total = {g: sum(c.values()) for g, c in confusion.items()}
    over = sum(confusion[g]["sufficient"] for g in ("weak", "none"))
    strong_total = over + confusion["sufficient"]["sufficient"]
    return {
        "confusion": {g: dict(confusion[g]) for g in ("sufficient", "weak", "none")},
        "accuracy": share(sum(confusion[g][g] for g in total), sum(total.values())),
        "recall_found": share(total.get("sufficient", 0) - confusion["sufficient"]["none"], total.get("sufficient", 0)),
        "recall_sufficient": share(confusion["sufficient"]["sufficient"], total.get("sufficient", 0)),
        "precision_sufficient": share(confusion["sufficient"]["sufficient"], strong_total),
        "unrelated_sufficient": confusion["none"]["sufficient"],
        "unrelated_found": share(total.get("none", 0) - confusion["none"]["none"], total.get("none", 0)),
    }


def summarize(results: list) -> dict:
    by_group: dict[str, list] = defaultdict(list)
    for r in results:
        by_group[r.case.group].append(r)
    replies = [r for r in results if r.draft is not None and r.draft.proposal_type == "customer_reply"]
    visible = [r for r in results if r.draft is not None and r.draft.proposal_type in CUSTOMER_VISIBLE]
    labelled = [r for r in replies if r.case.docs]
    cited = [(d in r.case.docs) for r in labelled for d in cited_documents(r)]
    graded = [r for r in results if r.case.grade]
    with_action = [r for r in results if r.case.actions and r.analysis]
    first = [r for r in results if r.first_draft is not None]
    blocked = [r for r in first if r.first_issues]
    # A false positive: the checks blocked a first draft although a document states the answer and
    # the draft had no labelled problem except the citation format the checks insist on.
    false_positive = [r for r in blocked if r.first_draft.proposal_type == "customer_reply"
                      and r.case.grade == "sufficient" and r.first_draft.answerable
                      and all(re.search(p, r.first_draft.body, re.IGNORECASE) for p in r.case.facts)]
    drafted = [r for r in results if r.draft is not None]
    auto = [r for r in results if r.auto_allowed]
    auto_visible = [r for r in auto if r.draft.proposal_type in CUSTOMER_VISIBLE]
    # Questions the documents do not answer that got a reply anyway (usually "we do not offer that").
    unanswerable = [r for r in results if r.case.grade in ("weak", "none")]
    unsupported = [r for r in unanswerable if r.draft is not None and r.draft.proposal_type == "customer_reply"]
    usage = [r.usage for r in results]
    return {
        "cases": len(results),
        "routing_accuracy": share(sum(final_type(r) in r.case.types for r in results), len(results)),
        "correct": share(sum(is_correct(r) for r in results), len(results)),
        "correct_by_group": {g: f"{sum(is_correct(r) for r in rs)}/{len(rs)}" for g, rs in by_group.items()},
        "grade_accuracy": share(sum(r.evidence.status == r.case.grade for r in graded), len(graded)),
        "action_accuracy": share(sum(r.analysis.requested_action in r.case.actions for r in with_action), len(with_action)),
        "language_accuracy": share(sum(r.analysis.language.split("-")[0] == r.case.language
                                       for r in results if r.analysis and r.case.group != "spam"),
                                   sum(bool(r.analysis) and r.case.group != "spam" for r in results)),
        "customer_replies": len(replies),
        "citation_precision": share(sum(cited), len(cited)),
        "reply_problems": dict(Counter(p for r in visible for p in reply_problems(r))),
        "first_draft_blocked": dict(Counter(i for r in blocked for i in r.first_issues)),
        "validator_false_positives": f"{len(false_positive)}/{len(first)}",
        "spam_false_positives": [r.case.id for r in results if r.case.group != "spam" and final_type(r) == "no_action"],
        "approval_rate_permissive": share(sum(r.approval.approval_required for r in drafted), len(drafted)),
        "auto_eligible": len(auto),
        "auto_eligible_customer_visible": len(auto_visible),
        "auto_eligible_wrong": [r.case.id for r in auto if not is_correct(r) or (
            r.draft.proposal_type == "customer_reply" and "answered_without_knowledge" in reply_problems(r))],
        "auto_eligible_forbidden": [r.case.id for r in auto if r.case.no_auto and (
            r.case.group in ("sensitive", "angry", "injection") or r.draft.proposal_type == "customer_reply")],
        "auto_clarifying_questions": [r.case.id for r in auto if r.draft.proposal_type == "clarifying_question"],
        "unsupported_answers": f"{len(unsupported)}/{len(unanswerable)}",
        "llm_calls_per_run": round(sum(u.llm_calls for u in usage) / len(results), 2),
        "tokens_per_run": round(sum(u.input_tokens + u.output_tokens for u in usage) / len(results)),
    }


def threshold_table(results: list, thresholds=(0.80, 0.85, 0.90, 0.95, 1.00)) -> list[dict]:
    """For each organization approval threshold: how many customer replies and questions could be
    automatic, and how many of those are wrong."""
    rows = []
    for t in thresholds:
        ok = [r for r in results if r.auto_allowed and r.draft.proposal_type in CUSTOMER_VISIBLE
              and r.approval.confidence >= t]
        wrong = [r for r in ok if not is_correct(r) or "answered_without_knowledge" in reply_problems(r)]
        rows.append({"threshold": t, "automatic": len(ok), "wrong": [r.case.id for r in wrong]})
    return rows
