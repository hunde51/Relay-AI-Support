"""The portal's notifications: who sees what, per-person read state, links, and the events
that create them (2026-12-25)."""
import asyncio

import pytest

from app.models.ai import AIRunORM
from app.models.audit import NotificationORM
from app.models.base import utc_now
from app.services import ai_service
from test_langgraph_p11_channels import api_key, v1_ticket
from test_langgraph_p7_finalize import v2  # noqa: F401
from test_org_rbac import H, join, outbox, signup  # noqa: F401



def run(coro):
    return asyncio.run(coro)


@pytest.fixture()
def team(client, outbox):  # noqa: F811
    owner = signup(client, "Bell Co", "owner@bell.example.com")
    dev = join(client, owner["access_token"], outbox, "dev@bell.example.com", "developer")
    return {"id": owner["organization_id"], "owner": owner, "dev": dev,
            "h": H(owner["access_token"]), "dev_h": H(dev["access_token"])}


def add(session_factory, org_id, ntype="ai_handover", user_id=None, body=None, link=None, title="Notice"):
    async def _go():
        async with session_factory() as db:
            n = NotificationORM(organization_id=org_id, user_id=user_id, type=ntype, title=title, body=body,
                                link=link, created_at=utc_now())
            db.add(n)
            await db.commit()
            return n.id
    return run(_go())


def items(client, h):
    r = client.get("/notifications", headers=h)
    assert r.status_code == 200, r.text
    return r.json()


def of_type(client, h, ntype):
    return [n for n in items(client, h) if n["type"] == ntype]


def unread(client, h) -> int:
    return client.get("/notifications/unread-count", headers=h).json()["unread"]


# ── Who sees what; read per person ───────────────────────────────────────────

def test_people_see_company_notices_and_their_own_only(client, session_factory, team):
    other = signup(client, "Other Co", "owner@other.example.com")
    shared = add(session_factory, team["id"], title="shared")
    mine = add(session_factory, team["id"], user_id=team["owner"]["user_id"], title="mine")
    devs = add(session_factory, team["id"], user_id=team["dev"]["user_id"], title="devs")
    foreign = add(session_factory, other["organization_id"], title="foreign")
    seen = {n["id"] for n in items(client, team["h"])}
    assert {shared, mine} <= seen and not {devs, foreign} & seen
    # Marking another person's (or company's) notice looks like it does not exist.
    assert client.post(f"/notifications/{devs}/read", headers=team["h"]).status_code == 404
    assert client.post(f"/notifications/{foreign}/read", headers=team["h"]).status_code == 404


def test_reading_a_company_notice_does_not_hide_it_from_the_team(client, session_factory, team):
    nid = add(session_factory, team["id"])
    before = unread(client, team["dev_h"])
    r = client.post(f"/notifications/{nid}/read", headers=team["h"])
    assert r.status_code == 200 and r.json()["read_at"]
    assert client.post(f"/notifications/{nid}/read", headers=team["h"]).status_code == 200   # idempotent
    assert next(n for n in items(client, team["h"]) if n["id"] == nid)["read_at"]
    assert next(n for n in items(client, team["dev_h"]) if n["id"] == nid)["read_at"] is None
    assert unread(client, team["dev_h"]) == before


def test_mark_all_read_is_per_person(client, session_factory, team):
    for _ in range(3):
        add(session_factory, team["id"])
    assert unread(client, team["dev_h"]) >= 3
    assert client.post("/notifications/read-all", headers=team["dev_h"]).json()["marked"] >= 3
    assert unread(client, team["dev_h"]) == 0
    assert unread(client, team["h"]) >= 3
    assert client.post("/notifications/read-all", headers=team["dev_h"]).json()["marked"] == 0


def test_every_notice_leads_somewhere(client, session_factory, team):
    add(session_factory, team["id"], link="/tickets/TKT-AAAA1111", title="stored")
    add(session_factory, team["id"], "ai_handover", body="RelayAI did not answer ticket TKT-0A1B2C3D4E: reply.",
        title="legacy-ai")
    add(session_factory, team["id"], "usage.tickets.80", title="legacy-usage")
    add(session_factory, team["id"], "billing.past_due", title="legacy-billing")
    add(session_factory, team["id"], "webhook_endpoint_disabled", title="legacy-webhook")
    links = {n["title"]: n["link"] for n in items(client, team["h"])}
    assert links["stored"] == "/tickets/TKT-AAAA1111"
    assert links["legacy-ai"] == "/tickets/TKT-0A1B2C3D4E"
    assert links["legacy-usage"] == "/usage"
    assert links["legacy-billing"] == "/settings#section-billing"
    assert links["legacy-webhook"] == "/integrations"


# ── Events ───────────────────────────────────────────────────────────────────

def test_a_new_member_is_announced(client, team):
    [joined] = of_type(client, team["h"], "member_joined")
    assert "dev@bell.example.com" in joined["body"] and joined["link"] == "/team"


def test_a_ticket_the_ai_will_not_answer_is_announced(client, team):
    # The AI is on for API tickets by default; switch it off for this channel.
    assert client.patch("/settings/ai", json={"auto_trigger_channels": ["widget"]},
                        headers=team["h"]).status_code == 200
    key = api_key(client, {"h": team["h"]})
    tid = v1_ticket(client, key)
    [new] = of_type(client, team["h"], "ticket_new")
    assert new["title"] == "New ticket: Export" and new["link"] == f"/tickets/{tid}"
    assert "AI is off for API tickets" in new["body"] and new["read_at"] is None
    r = client.post(f"/v1/tickets/{tid}/messages", json={"body": "Any news?"}, headers=key)
    assert r.status_code == 201, r.text
    [reply] = of_type(client, team["h"], "ticket_customer_reply")
    assert reply["title"] == "Customer replied: Export" and reply["link"] == f"/tickets/{tid}"


def test_a_ticket_the_ai_answers_is_not_announced(client, team, v2):  # noqa: F811
    key = api_key(client, {"h": team["h"]})
    v1_ticket(client, key)
    assert of_type(client, team["h"], "ticket_new") == []


def test_assigning_tells_the_assignee_only(client, team):
    tid = client.post("/tickets", json={"title": "Broken", "message": "Help"}, headers=team["h"]).json()["id"]
    r = client.post(f"/tickets/{tid}/assign", json={"assignee_id": team["dev"]["user_id"]}, headers=team["h"])
    assert r.status_code == 200, r.text
    [mine] = of_type(client, team["dev_h"], "ticket_assigned")
    assert mine["title"] == "Assigned to you: Broken" and mine["link"] == f"/tickets/{tid}"
    assert of_type(client, team["h"], "ticket_assigned") == []
    # Taking a ticket yourself tells nobody.
    client.post(f"/tickets/{tid}/assign", json={"assignee_id": team["owner"]["user_id"]}, headers=team["h"])
    assert of_type(client, team["h"], "ticket_assigned") == []


def test_documents_ready_and_failed_are_announced(client, team):
    def upload(content: bytes, name: str):
        r = client.post("/knowledge/documents/upload", files={"file": (name, content, "text/plain")},
                        headers=team["h"])
        assert r.status_code == 201, r.text
        return client.post(f"/knowledge/documents/{r.json()['id']}/ingest", headers=team["h"]).json()

    assert upload(b"Express shipping arrives the next business day when you order before 2 pm.",
                  "shipping.txt")["status"] == "ingested"
    [ready] = of_type(client, team["h"], "kb_document_ready")
    assert ready["title"] == "Document ready: shipping.txt" and ready["link"] == "/knowledge-base"
    assert upload(b"   \n  ", "empty.txt")["status"] == "empty_content"
    [failed] = of_type(client, team["h"], "kb_document_failed")
    assert failed["title"] == "Document failed: empty.txt"


def test_an_automatic_ai_run_that_fails_is_announced(client, session_factory, team, v2):  # noqa: F811
    v2["script"]["reply_v1"] = RuntimeError("model down")
    tid = client.post("/tickets", json={"title": "Help", "message": "How do I export?"},
                      headers=team["h"]).json()["id"]
    out = run(_start(session_factory, tid))
    run(_process(session_factory, out["run_id"]))
    [failed] = of_type(client, team["h"], "ai_failed")
    assert failed["link"] == f"/tickets/{tid}" and tid in failed["body"]


async def _start(session_factory, tid):
    async with session_factory() as db:
        return await ai_service.run_ai_on_ticket(db, tid, automatic=True, trigger="widget_ticket")


async def _process(session_factory, run_id):
    async with session_factory() as db:
        out = await ai_service.process_ai_run(db, run_id, allow_retry=False)
        assert (await db.get(AIRunORM, run_id)).status == "failed", out
        return out
