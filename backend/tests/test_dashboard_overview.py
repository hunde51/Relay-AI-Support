"""GET /dashboard/overview — real organization metrics for one period."""
import asyncio
from datetime import timedelta

from sqlalchemy import update

from app.models.base import utc_now

PW = "Password123!"


def _signup(client, org: str, email: str) -> dict:
    r = client.post("/organizations", json={"org_name": org, "admin_email": email,
                                            "admin_name": "Owner", "password": PW})
    assert r.status_code == 201, r.text
    return r.json()


def _h(body: dict) -> dict:
    return {"Authorization": f"Bearer {body['access_token']}"}


def _ticket(client, body, title: str, priority: str = "medium") -> str:
    r = client.post("/tickets", json={"title": title, "message": "Help please", "priority": priority},
                    headers=_h(body))
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _db(session_factory, fn):
    async def _go():
        async with session_factory() as db:
            result = await fn(db)
            await db.commit()
            return result
    return asyncio.run(_go())


def _set(session_factory, ticket_id: str, **values):
    from app.models.ticket import TicketORM
    _db(session_factory, lambda db: db.execute(update(TicketORM).where(TicketORM.id == ticket_id).values(**values)))


def _overview(client, body, days: int = 30):
    r = client.get(f"/dashboard/overview?days={days}", headers=_h(body))
    assert r.status_code == 200, r.text
    return r.json()


def test_requires_sign_in_and_a_known_period(client):
    assert client.get("/dashboard/overview").status_code == 401
    body = _signup(client, "Period Co", "owner@period.example.com")
    assert client.get("/dashboard/overview?days=14", headers=_h(body)).status_code == 422
    for days in (7, 30, 90):
        assert _overview(client, body, days)["period"]["days"] == days


def test_new_organization_starts_at_zero(client):
    data = _overview(client, _signup(client, "Empty Co", "owner@empty.example.com"))
    t = data["tickets"]
    assert t["created"] == 0 and t["resolved"] == 0 and t["backlog"]["total"] == 0
    assert t["first_response_minutes"] is None and t["resolution_minutes"] is None
    assert data["ai"]["resolution_rate"] is None and data["ai"]["pending_approvals"] == 0
    assert data["team"]["members"] == 1
    assert [m["metric"] for m in data["plan"]["meters"]] == ["tickets", "ai_runs", "api_requests",
                                                              "knowledge_docs", "seats"]
    assert data["plan"]["name"] == "starter"
    assert data["recent_activity"] == []


def test_volume_has_one_point_per_day_including_empty_days(client):
    body = _signup(client, "Volume Co", "owner@volume.example.com")
    _ticket(client, body, "Today")
    volume = _overview(client, body, 7)["tickets"]["volume"]
    assert len(volume) == 8  # 7 days back through today, inclusive
    assert sum(p["created"] for p in volume) == 1
    assert volume[-1]["created"] == 1
    assert all(set(p) == {"day", "created", "resolved"} for p in volume)


def test_ticket_counts_backlog_and_attention(client, session_factory):
    body = _signup(client, "Metrics Co", "owner@metrics.example.com")
    now = utc_now()
    a = _ticket(client, body, "Open urgent", priority="critical")
    b = _ticket(client, body, "In progress")
    c = _ticket(client, body, "Resolved then closed")
    old = _ticket(client, body, "Previous period")
    _set(session_factory, a, sla_due_at=now - timedelta(hours=1))
    _set(session_factory, b, status="in_progress", assignee_id=body["user_id"])
    _set(session_factory, c, status="closed", created_at=now - timedelta(hours=3),
         first_response_at=now - timedelta(hours=2), resolved_at=now - timedelta(hours=1), closed_at=now)
    _set(session_factory, old, status="resolved", created_at=now - timedelta(days=40),
         first_response_at=now - timedelta(days=40) + timedelta(minutes=30), resolved_at=now - timedelta(days=39))

    t = _overview(client, body)["tickets"]
    assert t["created"] == 3 and t["created_previous"] == 1
    # The closed ticket still counts as resolved in the period it was resolved.
    assert t["resolved"] == 1 and t["resolved_previous"] == 1
    assert t["backlog"] == {"open": 1, "in_progress": 1, "waiting_on_customer": 0, "total": 2}
    assert t["unassigned"] == 1 and t["urgent"] == 1 and t["overdue"] == 1
    assert t["first_response_minutes"] == 60.0
    assert t["first_response_minutes_previous"] == 30.0
    assert t["resolution_minutes"] == 120.0


def test_test_environment_and_other_organizations_are_excluded(client, session_factory):
    mine = _signup(client, "Mine Co", "owner@mine.example.com")
    other = _signup(client, "Other Co", "owner@other.example.com")
    test_ticket = _ticket(client, mine, "Made with a test key")
    _set(session_factory, test_ticket, environment="test")
    _ticket(client, other, "Someone else's")
    data = _overview(client, mine)
    assert data["tickets"]["created"] == 0 and data["tickets"]["backlog"]["total"] == 0
    assert data["recent_activity"] == []


def test_recent_activity_lists_the_latest_ticket_events(client):
    body = _signup(client, "Activity Co", "owner@activity.example.com")
    tid = _ticket(client, body, "Printer on fire")
    activity = _overview(client, body)["recent_activity"]
    assert activity and activity[0]["title"] == "Ticket created"
    assert activity[0]["detail"] == "Printer on fire" and activity[0]["link"] == f"/tickets/{tid}"


def test_recent_activity_includes_key_documents_and_team_events(client, session_factory):
    body = _signup(client, "Feed Co", "owner@feed.example.com")
    r = client.post("/api-keys", json={"name": "Backend", "environment": "production",
                                       "scopes": ["tickets:read"]}, headers=_h(body))
    assert r.status_code == 201, r.text
    key_id = r.json()["id"]
    assert client.post(f"/api-keys/{key_id}/rotate", json={}, headers=_h(body)).status_code == 201
    _docs(session_factory, body["organization_id"], [("Refund policy", "ingested", 3)])
    feed = _overview(client, body)["recent_activity"]
    titles = [i["title"] for i in feed]
    # A rotation logs the new key too; the feed shows it once, as a rotation.
    assert titles.count("API key created") == 1 and titles.count("API key rotated") == 1
    created = next(i for i in feed if i["title"] == "API key created")
    assert created["detail"] == "Backend (live)" and created["actor"] == "Owner" and created["link"] == "/api-keys"
    assert {"Document uploaded", "Document processed"} <= set(titles)
    assert all(set(i) == {"id", "kind", "title", "detail", "actor", "link", "created_at"} for i in feed)


def _docs(session_factory, org_id: str, docs: list[tuple[str, str, int]]) -> None:
    """Seed documents as (title, status, chunk count) with an active version each."""
    from app.models.knowledge import (KnowledgeChunkORM, KnowledgeDocumentORM,
                                      KnowledgeDocumentVersionORM, KnowledgeSourceORM)

    async def _seed(db):
        source = KnowledgeSourceORM(organization_id=org_id, name="uploads")
        db.add(source)
        await db.flush()
        now = utc_now()
        for n, (title, status, chunks) in enumerate(docs):
            doc_id, ver_id = f"DOC-T{n}{org_id[-6:]}", f"KDV-T{n}{org_id[-6:]}"
            db.add(KnowledgeDocumentORM(id=doc_id, organization_id=org_id, source_id=source.id, title=title,
                                        content_type="text/plain", status=status, active_version_id=ver_id,
                                        created_at=now - timedelta(minutes=5), updated_at=now))
            await db.flush()
            db.add(KnowledgeDocumentVersionORM(id=ver_id, organization_id=org_id, document_id=doc_id,
                                               version_number=1, status=status, content_type="text/plain"))
            await db.flush()
            for c in range(chunks):
                db.add(KnowledgeChunkORM(organization_id=org_id, document_id=doc_id, version_id=ver_id,
                                         index_id="idx", chunk_index=str(c), content="text",
                                         content_hash=f"h{n}{c}"))
    _db(session_factory, _seed)


def _requests(session_factory, org_id: str, rows: list[tuple]) -> None:
    """Seed request-log rows as (method, path, status, environment, billable, created_at)."""
    from app.models.api_request_log import ApiRequestLogORM

    async def _seed(db):
        for n, (method, path, status, env, billable, at) in enumerate(rows):
            db.add(ApiRequestLogORM(organization_id=org_id, request_id=f"r{n}{org_id[-8:]}", method=method, path=path,
                                    status_code=status, environment=env, billable=billable, created_at=at))
    _db(session_factory, _seed)


def test_new_organization_sections(client):
    body = _signup(client, "Fresh Co", "owner@fresh.example.com")
    data = _overview(client, body, 7)
    assert data["company"]["name"] == "Fresh Co" and data["company"]["status"] == "active"
    assert data["company"]["active_since"]
    usage = data["usage"]
    assert usage["month_requests"] == 0 and usage["month_change"] is None and usage["requests"] == 0
    assert len(usage["daily"]) == 8 and all(set(p) == {"day", "requests"} for p in usage["daily"])
    assert [f["key"] for f in usage["features"]] == ["rag_search", "ticket_create", "ticket_read",
                                                     "customers", "knowledge", "other"]
    assert data["knowledge"] == {"total": 0, "ingested": 0, "processing": 0, "failed": 0, "chunks": 0}
    assert data["onboarding"] == {"api_key": False, "knowledge_uploaded": False, "ai_enabled": True,
                                  "rag_ready": False, "first_request": False}
    assert data["workflow"]["documents"] == 0 and data["workflow"]["ai_running"] == 0


def test_api_usage_counts_billable_production_requests_by_feature(client, session_factory):
    from app.services.dashboard_service import _month_bounds
    body = _signup(client, "Traffic Co", "owner@traffic.example.com")
    other = _signup(client, "Elsewhere Co", "owner@elsewhere.example.com")
    org = body["organization_id"]
    now = utc_now()
    _, prev_start, _ = _month_bounds(now)
    _requests(session_factory, org, [
        ("POST", "/v1/knowledge/search", 200, "production", True, now),
        ("POST", "/v1/knowledge/search", 200, "production", True, now),
        ("POST", "/v1/tickets", 201, "production", True, now),
        ("GET", "/v1/tickets/TCK-1", 200, "production", True, now),
        ("GET", "/v1/customers", 200, "production", True, now),
        ("GET", "/v1/knowledge/documents", 200, "production", True, now),
        ("POST", "/v1/knowledge/search", 500, "production", False, now),   # not billable
        ("POST", "/v1/knowledge/search", 200, "test", False, now),         # test key
        ("POST", "/v1/tickets", 201, "production", True, prev_start),      # last month
    ])
    _requests(session_factory, other["organization_id"], [("POST", "/v1/tickets", 201, "production", True, now)])
    usage = _overview(client, body, 7)["usage"]
    by_key = {f["key"]: f["requests"] for f in usage["features"]}
    assert by_key == {"rag_search": 2, "ticket_create": 1, "ticket_read": 1, "customers": 1,
                      "knowledge": 1, "other": 0}
    assert usage["requests"] == 6 and usage["daily"][-1]["requests"] == 6
    assert usage["test_requests"] == 1
    if (now - prev_start).days < 40:  # the seeded last-month row falls inside last month's same stretch
        assert usage["month_change"] == 5.0
    data = _overview(client, body, 7)
    assert data["onboarding"]["first_request"] is True and data["workflow"]["searches"] == 2


def test_knowledge_onboarding_and_workflow(client, session_factory):
    from app.models.org import OrganizationSettingsORM
    body = _signup(client, "Docs Co", "owner@docs.example.com")
    org = body["organization_id"]
    _docs(session_factory, org, [("Guide", "ingested", 4), ("Queued", "pending", 0),
                                 ("Broken", "failed", 0), ("Blank", "empty_content", 0)])
    data = _overview(client, body)
    assert data["knowledge"] == {"total": 4, "ingested": 1, "processing": 1, "failed": 2, "chunks": 4}
    assert data["onboarding"]["knowledge_uploaded"] and data["onboarding"]["rag_ready"]
    assert data["workflow"]["processing"] == 1 and data["workflow"]["failed"] == 2
    assert data["attention"]["knowledge_failed"] == 2

    async def _ai_off(db):
        row = await db.get(OrganizationSettingsORM, org)
        if row is None:
            db.add(OrganizationSettingsORM(organization_id=org, ai_enabled=False))
        else:
            row.ai_enabled = False
    _db(session_factory, _ai_off)
    onboarding = _overview(client, body)["onboarding"]
    assert onboarding["ai_enabled"] is False and onboarding["rag_ready"] is False


def test_request_health_is_admin_only(client, session_factory):
    from app.models.org import UserORM
    body = _signup(client, "Health Co", "owner@health.example.com")
    api = _overview(client, body)["api"]
    assert api == {"requests": 0, "client_errors": 0, "server_errors": 0, "error_rate": None,
                   "avg_latency_ms": None}

    _db(session_factory, lambda db: db.execute(
        update(UserORM).where(UserORM.id == body["user_id"]).values(role="viewer")))
    data = _overview(client, body)
    assert data["api"] is None
    # Aggregate counts stay readable for every role.
    assert data["tickets"]["created"] == 0 and data["usage"]["requests"] == 0
