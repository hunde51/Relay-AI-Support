"""Live RAG suite (doc 21, stage 10). OPT-IN: real Gemini embeddings and LLM, real Qdrant.

Skipped unless all of these are set:

    RUN_LIVE_RAG=1
    LIVE_GEMINI_API_KEY=<real key>     (conftest forces GEMINI_API_KEY=test-key for every test,
                                        so the real key needs its own variable)
    LIVE_QDRANT_URL=http://localhost:6333   (a reachable Qdrant server; LIVE_QDRANT_API_KEY optional)

Run:  RUN_LIVE_RAG=1 LIVE_GEMINI_API_KEY=... LIVE_QDRANT_URL=http://localhost:6333 \
      venv/bin/python -m pytest -q -s tests/test_rag_live.py

It writes only to a dedicated collection (``<current collection>_livetest_<random>``) that is
deleted afterwards; companies live in the in-memory test database. ``-s`` shows the
calibration table, which goes into doc 21 together with the chosen threshold.
"""
from __future__ import annotations

import os
import secrets
import statistics

import pytest

pytestmark = pytest.mark.skipif(
    not (os.environ.get("RUN_LIVE_RAG") == "1" and os.environ.get("LIVE_GEMINI_API_KEY")
         and os.environ.get("LIVE_QDRANT_URL")),
    reason="live RAG suite: set RUN_LIVE_RAG=1, LIVE_GEMINI_API_KEY and LIVE_QDRANT_URL",
)

from tests.test_rag_two_company import (  # noqa: E402  (shared document builders and helpers)
    DOCX, FILLER, PDF, delivery_docx, make_pdf, signup, upload, with_session,
)

REFUND_POLICY = make_pdf([FILLER, [
    "Refund policy",
    "Refunds are issued within 30 days of purchase for unused items.",
    "After 30 days we can offer store credit instead of a refund.",
]])
RETURN_SHIPPING = (
    b"Return shipping policy. Customers pay the cost of return shipping unless the item arrived "
    b"damaged or we sent the wrong item. Use the prepaid label only for damaged or wrong items."
)
WARRANTY = (
    b"Warranty terms. Electronics carry a one-year limited warranty against manufacturing defects. "
    b"The warranty does not cover accidental damage or normal wear."
)

QUERIES = {
    "relevant": [
        "What is the refund window?",
        "How many days do I have to request a refund?",
        "Can I get a refund within 30 days of purchase?",
        "refund policy for unused items",
        "Is there a time limit for refunds?",
    ],
    "indirect": [
        "Can I still get my money back after three weeks?",
        "I bought this a fortnight ago and changed my mind, can I return it for cash?",
        "How long until it is too late to be reimbursed?",
        "Is it possible to be paid back for something I never used?",
        "What happens if I want my money back after a month and a half?",
    ],
    "irrelevant": [
        "What will the weather be like tomorrow?",
        "What are your office opening hours on Sunday?",
        "How do I reset my password?",
        "Do you sponsor football teams?",
        "What is the capital of Australia?",
    ],
    "similar": [  # expected top-1 title
        ("Who pays for return shipping?", "return_shipping.txt"),
        ("Do I need to pay postage to send an item back?", "return_shipping.txt"),
        ("Is accidental damage covered by the warranty?", "warranty.txt"),
        ("How long is the warranty on electronics?", "warranty.txt"),
        ("How many days do I have to ask for a refund?", "refund_policy.pdf"),
    ],
}


@pytest.fixture()
def live(monkeypatch):
    from qdrant_client import QdrantClient

    from app.ai_engine import vector_store
    from app.core.config import settings
    from app.services import rag_service

    monkeypatch.setattr(settings, "GEMINI_API_KEY", os.environ["LIVE_GEMINI_API_KEY"])
    vector_store._embeddings.clear()  # no client cached with the test key
    client = QdrantClient(url=os.environ["LIVE_QDRANT_URL"], api_key=os.environ.get("LIVE_QDRANT_API_KEY"),
                          timeout=30)
    collection = f"{vector_store.collection_name()}_livetest_{secrets.token_hex(3)}"
    monkeypatch.setattr(rag_service, "get_index", lambda: (client, collection))
    monkeypatch.setattr(rag_service, "get_embeddings", vector_store.get_embeddings)
    yield client, collection
    try:
        client.delete_collection(collection)
    finally:
        vector_store._embeddings.clear()
        client.close()


def _search_raw(session_factory, org, query):
    """All scores (threshold 0) so the calibration sees the full distribution. Uses the test
    database session (the app's own SessionLocal points at another database)."""
    from app.services import rag_service

    return with_session(session_factory, lambda db: rag_service.search_knowledge(
        query, top_k=5, organization_id=org["organization_id"], score_threshold=0.0, db=db))


REFUND_QUESTION = "Can I still get a refund after three weeks?"


def test_live_retrieval_two_companies(client, live, session_factory):
    """Real Gemini embeddings, real Qdrant, no LLM: Alpha's question finds Alpha's page 2;
    Beta never sees Alpha's document, and vice versa."""
    alpha = signup(client, "Alpha Retrieval", "owner@alpha-ret.example.com")
    beta = signup(client, "Beta Retrieval", "owner@beta-ret.example.com")
    a_doc = upload(client, alpha, REFUND_POLICY, "refund_policy.pdf", PDF)
    b_doc = upload(client, beta, delivery_docx(), "delivery_policy.docx", DOCX)
    assert a_doc["status"] == "ingested" and b_doc["status"] == "ingested"

    def api_search(org, query):
        r = client.post("/knowledge/search", json={"query": query}, headers=org["h"])
        assert r.status_code == 200, r.text
        return r.json()["results"]

    [top, *_] = api_search(alpha, REFUND_QUESTION)
    print(f"\nALPHA top: score={top['score']} pages={top['page_start']}-{top['page_end']} :: {top['content'][-90:]}")
    assert top["document_id"] == a_doc["id"] and top["page_start"] == 2 and "30 days" in top["content"]
    assert all(r["document_id"] != a_doc["id"] for r in api_search(beta, REFUND_QUESTION))
    delivery = api_search(beta, "How long does delivery take?")
    assert delivery and delivery[0]["document_id"] == b_doc["id"]
    assert all(r["document_id"] != b_doc["id"] for r in api_search(alpha, "How long does delivery take?"))


def test_live_end_to_end_two_companies(client, live, session_factory):
    from sqlalchemy import select

    from app.db.models import AIResponseORM, AIRunORM, AIStepORM
    from app.services import ai_service

    alpha = signup(client, "Alpha Live", "owner@alpha-live.example.com")
    beta = signup(client, "Beta Live", "owner@beta-live.example.com")
    a_doc = upload(client, alpha, REFUND_POLICY, "refund_policy.pdf", PDF)
    upload(client, beta, delivery_docx(), "delivery_policy.docx", DOCX)
    assert a_doc["status"] == "ingested", a_doc

    def ai_run(org):
        t = client.post("/tickets", json={"title": "Refund after three weeks", "message": REFUND_QUESTION},
                        headers=org["h"])
        assert t.status_code == 201, t.text

        async def _seed(db):
            row = AIRunORM(organization_id=org["organization_id"], ticket_id=t.json()["id"], status="queued",
                           model_name="live")
            db.add(row)
            await db.commit()
            return row.id

        run_id = with_session(session_factory, _seed)
        with_session(session_factory, lambda db: ai_service.process_ai_run(db, run_id))

        async def _resp(db):
            run_row = await db.get(AIRunORM, run_id)
            steps = (await db.execute(select(AIStepORM).where(AIStepORM.ai_run_id == run_id)
                                      .order_by(AIStepORM.created_at))).scalars().all()
            print(f"\nRUN {org['org_name'] if 'org_name' in org else org['organization_id']}: status={run_row.status} "
                  f"decision={run_row.final_decision} risk={run_row.risk_level} error={run_row.error}")
            for st in steps:
                out = st.output or {}
                print(f"  step {st.step_name}: {st.status} {str(out)[:160]}")
            return run_row, (await db.execute(
                select(AIResponseORM).where(AIResponseORM.ai_run_id == run_id))).scalars().all()
        return with_session(session_factory, _resp)

    run_row, replies = ai_run(alpha)
    assert run_row.status in ("completed", "needs_review"), run_row.error
    print("OUTCOME:", run_row.graph_version, run_row.model_name, run_row.prompt_tokens, run_row.completion_tokens,
          {k: run_row.outcome[k] for k in ("proposal_type", "generated_by", "policy_reasons", "errors")})
    assert run_row.outcome["errors"] == []
    assert replies, f"no AI response (decision={run_row.final_decision})"
    reply = replies[0]
    print("\nALPHA DRAFT:", reply.body)
    refs = (reply.citations or {}).get("references", [])
    if reply.body and "[1]" in reply.body:
        assert refs and refs[0]["document_id"] == a_doc["id"]
        assert "30" in reply.body

    _, beta_replies = ai_run(beta)
    for r in beta_replies:
        for ref in (r.citations or {}).get("references", []) if isinstance(r.citations, dict) else []:
            assert ref["document_id"] != a_doc["id"]


def test_live_threshold_calibration(client, live, session_factory):
    alpha = signup(client, "Alpha Calibration", "owner@alpha-cal.example.com")
    upload(client, alpha, REFUND_POLICY, "refund_policy.pdf", PDF)
    upload(client, alpha, RETURN_SHIPPING, "return_shipping.txt", "text/plain")
    upload(client, alpha, WARRANTY, "warranty.txt", "text/plain")

    table: dict[str, list[float]] = {}
    for category in ("relevant", "indirect", "irrelevant"):
        for q in QUERIES[category]:
            hits = _search_raw(session_factory, alpha, q)
            refund = [h["score"] for h in hits if h["title"] == "refund_policy.pdf"]
            best = max(refund) if category != "irrelevant" else max((h["score"] for h in hits), default=0.0)
            table.setdefault(category, []).append(best)
            print(f"{category:<10} {best:.4f}  {q}")
    correct = 0
    for q, expected in QUERIES["similar"]:
        hits = _search_raw(session_factory, alpha, q)
        top = hits[0]["title"] if hits else None
        correct += top == expected
        print(f"similar    {hits[0]['score'] if hits else 0:.4f}  top={top} expected={expected}  {q}")

    print("\nCALIBRATION (best score per query)")
    for category, scores in table.items():
        print(f"  {category:<10} min={min(scores):.4f} max={max(scores):.4f} mean={statistics.mean(scores):.4f}")
    recall_floor = min(table["relevant"] + table["indirect"])
    noise_ceiling = max(table["irrelevant"])
    print(f"  gap (lowest indirect/relevant - highest irrelevant) = {recall_floor - noise_ceiling:+.4f}")
    print(f"  similar-document top-1 accuracy = {correct}/{len(QUERIES['similar'])}")
    if recall_floor > noise_ceiling:
        print(f"  threshold rule: highest value keeping 100% recall = {recall_floor:.4f} "
              f"(irrelevant max {noise_ceiling:.4f} stays below)")
    else:
        print("  distributions OVERLAP: favour recall, rely on the 'documents do not answer' path; record it")
    assert correct >= 4, "similar-document ranking is too weak"
