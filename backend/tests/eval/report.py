"""Prints the evaluation report from the recordings (no network; docs/recovery/31-langgraph-p9-evaluation.md).

    cd backend && venv/bin/python tests/eval/report.py [--strong 0.70] [--threshold 0.63] [--texts]

``--texts`` also prints every customer-visible text, for the human review of unsupported claims.
Changing ``--strong`` can route a case to a prompt that was never recorded; those are listed.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from dataclasses import replace
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parents[1]), str(HERE.parent), str(HERE)]
import conftest  # noqa: E402,F401  (the test settings: no real services)

import harness  # noqa: E402
import metrics  # noqa: E402
from dataset import CASES  # noqa: E402
from app.ai_engine.workflow.context import default_settings  # noqa: E402


async def _replay(recordings, settings):
    results, missing = [], []
    for case in CASES:
        try:
            results.append(await harness.run_case(case, recordings, settings=settings))
        except harness.NotRecorded as exc:
            missing.append(str(exc))
    return results, missing


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--strong", type=float)
    parser.add_argument("--threshold", type=float)
    parser.add_argument("--texts", action="store_true")
    args = parser.parse_args()
    settings = default_settings()
    if args.strong is not None:
        settings = replace(settings, knowledge_strong_score=args.strong)
    if args.threshold is not None:
        settings = replace(settings, knowledge_score_threshold=args.threshold)
    recordings = harness.Recordings.load()
    results, missing = asyncio.run(_replay(recordings, settings))

    print("recorded:", json.dumps(recordings.meta, sort_keys=True))
    if missing:
        print(f"NOT RECORDED ({len(missing)}):", "; ".join(missing))
    print(json.dumps(metrics.summarize(results), indent=1, ensure_ascii=False))
    for r in results:
        if not metrics.is_correct(r):
            print(f"WRONG {r.case.id}: {metrics.final_type(r)}, evidence {r.evidence.status}"
                  + (f", {metrics.reply_problems(r)}" if r.draft and r.draft.proposal_type in metrics.CUSTOMER_VISIBLE else ""))
    rows = metrics.retrieval_rows(recordings)
    print("\nstrong line (score only):")
    for strong in (0.64, 0.65, 0.66, 0.67, 0.68, 0.70, 0.72, 0.75):
        g = metrics.grading(rows, settings.knowledge_score_threshold, strong)
        print(f"  {strong:.2f}  recall {g['recall_sufficient']:.3f}  precision {g['precision_sufficient']:.3f}"
              f"  unrelated {g['unrelated_sufficient']}")
    print("\norganization approval threshold (everything automated):")
    for row in metrics.threshold_table(results):
        print(f"  {row['threshold']:.2f}  automatic {row['automatic']}  wrong {row['wrong']}")
    if args.texts:
        print()
        for r in results:
            if r.draft is not None and r.draft.proposal_type in metrics.CUSTOMER_VISIBLE:
                print(f"[{r.case.id}] {r.draft.proposal_type} auto={r.auto_allowed}\n  Q: {r.case.text}\n  A: {r.draft.body}")


if __name__ == "__main__":
    main()
