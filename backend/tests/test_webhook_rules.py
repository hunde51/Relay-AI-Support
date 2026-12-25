"""Webhooks business rules (doc 17).

URL safety (SSRF), event catalog and environment routing, payload v1 and signatures,
durable delivery (claim, retries, maintenance), endpoint lifecycle, secrets, history,
retention, isolation and permissions.

No real network: the autouse ``webhook_sandbox`` fixture (conftest) provides a fake DNS
resolver, an ``httpx.MockTransport`` client and a broker-less queue.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
from datetime import timedelta

import httpx
import pytest
from sqlalchemy import select, update

from app.core import webhook_policy as wp
from app.core.config import settings
from app.core.encrypt import decrypt_webhook_secret
from app.models.audit import AuditLogORM, NotificationORM
from app.models.base import utc_now
from app.models.org import OrganizationORM
from app.models.webhook import WebhookDeliveryAttemptORM, WebhookDeliveryORM, WebhookEndpointORM
from app.services import webhook_service as ws

PW = "Password123!"
URL = "https://hooks.example.com/relayai"


# ── helpers ──────────────────────────────────────────────────────────────────

def H(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def code(resp) -> str | None:
    d = resp.json().get("detail")
    return d.get("code") if isinstance(d, dict) else None


def reason(resp) -> str | None:
    return resp.json()["detail"].get("reason")


def run(coro):
    return asyncio.run(coro)


def signup(client, org_name: str, email: str) -> dict:
    r = client.post("/organizations", json={
        "org_name": org_name, "admin_email": email, "admin_name": "Owner", "password": PW,
    })
    assert r.status_code == 201, r.text
    return r.json()


@pytest.fixture()
def outbox(monkeypatch):
    sent: list[dict] = []
    monkeypatch.setattr("app.api.invitations.send_invitation_email", lambda **kw: sent.append(kw) or True)
    return sent


def join(client, admin_token, outbox, email, role) -> dict:
    r = client.post("/invitations", json={"email": email, "role": role}, headers=H(admin_token))
    assert r.status_code == 201, r.text
    r = client.post("/invitations/accept", json={"token": outbox[-1]["plain_token"], "name": role.title(), "password": PW})
    assert r.status_code == 200, r.text
    return r.json()


@pytest.fixture()
def org(client, outbox):
    owner = signup(client, "Acme", "owner@acme.example.com")
    dev = join(client, owner["access_token"], outbox, "dev@acme.example.com", "developer")
    viewer = join(client, owner["access_token"], outbox, "viewer@acme.example.com", "viewer")
    return {
        "id": owner["organization_id"],
        "h": H(owner["access_token"]),
        "dev_h": H(dev["access_token"]),
        "dev_id": dev.get("user_id") or dev.get("user", {}).get("id"),
        "viewer_h": H(viewer["access_token"]),
    }


@pytest.fixture()
def other(client):
    owner = signup(client, "Rival", "owner@rival.example.com")
    return {"id": owner["organization_id"], "h": H(owner["access_token"])}


def endpoint(client, h, url=URL, events=("ticket.created",), environment="production", **extra) -> dict:
    r = client.post("/webhooks/endpoints", json={
        "url": url, "events": list(events), "environment": environment, **extra,
    }, headers=h)
    assert r.status_code == 201, r.text
    return r.json()


def ticket(client, h, title="Help") -> dict:
    r = client.post("/tickets", json={"title": title, "message": "Broken"}, headers=h)
    assert r.status_code == 201, r.text
    return r.json()


def rows(sf, model, *where, order=None):
    async def _go():
        async with sf() as db:
            stmt = select(model).where(*where)
            if order is not None:
                stmt = stmt.order_by(order)
            return list((await db.execute(stmt)).scalars().all())
    return run(_go())


def one(sf, model, *where):
    found = rows(sf, model, *where)
    assert len(found) == 1, found
    return found[0]


def deliveries(sf, endpoint_id=None):
    where = [WebhookDeliveryORM.endpoint_id == endpoint_id] if endpoint_id else []
    return rows(sf, WebhookDeliveryORM, *where, order=WebhookDeliveryORM.created_at)


def deliver(sf, delivery_id, now=None) -> str:
    async def _go():
        async with sf() as db:
            return await ws.deliver_webhook(db, delivery_id, now)
    return run(_go())


def maintenance(sf, now=None) -> dict:
    async def _go():
        async with sf() as db:
            return await ws.run_maintenance(db, now)
    return run(_go())


def exec_sql(sf, stmt):
    async def _go():
        async with sf() as db:
            await db.execute(stmt)
            await db.commit()
    run(_go())


def attempts(sf, delivery_id):
    return rows(sf, WebhookDeliveryAttemptORM, WebhookDeliveryAttemptORM.delivery_id == delivery_id,
                order=WebhookDeliveryAttemptORM.attempt)


def staged_one(client, org, sf, ep=None, **kw):
    """Endpoint + one committed ticket.created delivery (pending, not yet sent)."""
    ep = ep or endpoint(client, org["h"], **kw)
    ticket(client, org["h"])
    [d] = deliveries(sf, ep["id"])
    assert d.status == "pending"
    return ep, d


# ── Stage 2: URL safety ──────────────────────────────────────────────────────

def test_http_refused_unless_development_with_flag(client, org, monkeypatch):
    r = client.post("/webhooks/endpoints", json={"url": "http://hooks.example.com/x", "events": ["ticket.created"]},
                    headers=org["h"])
    assert r.status_code == 422 and code(r) == "invalid_webhook_url" and reason(r) == "scheme"
    monkeypatch.setattr(settings, "WEBHOOK_ALLOW_INSECURE", True)
    r = client.post("/webhooks/endpoints", json={"url": "http://hooks.example.com/x", "events": ["ticket.created"]},
                    headers=org["h"])
    assert r.status_code == 422  # flag alone is not enough outside development
    monkeypatch.setattr(settings, "ENVIRONMENT", "development")
    endpoint(client, org["h"], url="http://hooks.example.com/x")
    for bad in ("ftp://hooks.example.com/x", "javascript:alert(1)", "file:///etc/passwd"):
        r = client.post("/webhooks/endpoints", json={"url": bad, "events": ["ticket.created"]}, headers=org["h"])
        assert r.status_code == 422 and reason(r) in ("scheme", "invalid")


@pytest.mark.parametrize("url,why", [
    ("https://user:pw@hooks.example.com/x", "credentials"),
    ("https://user@hooks.example.com/x", "credentials"),
    ("https://hooks.example.com/" + "a" * 2100, "too_long"),
    ("https://nowhere.invalid/x", "unresolvable"),
    ("https:///nohost", "invalid"),
    ("", "invalid"),
])
def test_url_rules_422(client, org, url, why):
    r = client.post("/webhooks/endpoints", json={"url": url, "events": ["ticket.created"]}, headers=org["h"])
    assert r.status_code == 422, r.text
    assert code(r) == "invalid_webhook_url" and reason(r) == why
    assert "message" in r.json()["detail"]


@pytest.mark.parametrize("host", [
    "127.0.0.1", "10.0.0.5", "172.16.5.4", "172.31.255.1", "192.168.0.10", "169.254.169.254",
    "100.64.1.1", "0.0.0.0", "224.0.0.251", "[::1]", "[fc00::1]", "[fd00:ec2::254]", "[fe80::1]",
    "[::ffff:127.0.0.1]", "[::ffff:169.254.169.254]", "[64:ff9b::a9fe:a9fe]",
])
def test_blocked_ranges_refused_as_bare_ip(client, org, host):
    r = client.post("/webhooks/endpoints", json={"url": f"https://{host}/hook", "events": ["ticket.created"]},
                    headers=org["h"])
    assert r.status_code == 422 and reason(r) == "resolves_to_private", (host, r.text)


def test_hostname_resolving_to_private_refused(client, org, webhook_sandbox):
    webhook_sandbox.dns["internal.example.com"] = ["10.1.2.3"]
    webhook_sandbox.dns["mixed.example.com"] = ["93.184.216.34", "127.0.0.1"]  # ANY private address
    webhook_sandbox.dns["metadata.example.com"] = ["::ffff:169.254.169.254"]
    for host in ("internal.example.com", "mixed.example.com", "metadata.example.com"):
        r = client.post("/webhooks/endpoints", json={"url": f"https://{host}/x", "events": ["ticket.created"]},
                        headers=org["h"])
        assert r.status_code == 422 and reason(r) == "resolves_to_private", host
    endpoint(client, org["h"], url="https://8.8.8.8/hook")  # public bare IP is fine


def test_private_targets_override_ignored_in_production(client, org, monkeypatch):
    monkeypatch.setattr(settings, "WEBHOOK_ALLOW_PRIVATE_TARGETS", True)
    endpoint(client, org["h"], url="https://127.0.0.1:8443/hook")
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    r = client.post("/webhooks/endpoints", json={"url": "https://127.0.0.1/hook", "events": ["ticket.created"]},
                    headers=org["h"])
    assert r.status_code == 422 and reason(r) == "resolves_to_private"


@pytest.mark.parametrize("target", [
    "169.254.169.254", "[fe80::1]", "[::ffff:169.254.169.254]", "[64:ff9b::a9fe:a9fe]", "[fd00:ec2::254]",
    "168.63.129.16", "100.100.100.200", "0.0.0.0", "[::]", "224.0.0.1",
])
def test_metadata_and_link_local_refused_even_with_private_targets_allowed(client, org, monkeypatch, target):
    monkeypatch.setattr(settings, "WEBHOOK_ALLOW_PRIVATE_TARGETS", True)
    r = client.post("/webhooks/endpoints", json={"url": f"https://{target}/latest", "events": ["ticket.created"]},
                    headers=org["h"])
    assert r.status_code == 422 and reason(r) == "resolves_to_private", target


def test_metadata_hostname_refused_even_with_private_targets_allowed(client, org, monkeypatch, webhook_sandbox):
    monkeypatch.setattr(settings, "WEBHOOK_ALLOW_PRIVATE_TARGETS", True)
    webhook_sandbox.dns["metadata.google.internal"] = ["169.254.169.254"]
    r = client.post("/webhooks/endpoints", json={"url": "https://metadata.google.internal/x", "events": ["ticket.created"]},
                    headers=org["h"])
    assert r.status_code == 422 and reason(r) == "resolves_to_private"
    endpoint(client, org["h"], url="https://10.0.0.5/hook")          # ordinary private targets still work


def test_rebinding_to_metadata_with_private_targets_allowed_not_sent(client, org, session_factory, webhook_sandbox,
                                                                    monkeypatch):
    monkeypatch.setattr(settings, "WEBHOOK_ALLOW_PRIVATE_TARGETS", True)
    webhook_sandbox.dns["rebind2.example.com"] = ["10.0.0.7"]
    ep, d = staged_one(client, org, session_factory, url="https://rebind2.example.com/x")
    webhook_sandbox.dns["rebind2.example.com"] = ["169.254.169.254"]
    assert deliver(session_factory, d.id) == "failed"
    assert webhook_sandbox.requests == []


def test_dns_rebinding_at_send_time_not_sent_not_retried(client, org, session_factory, webhook_sandbox):
    webhook_sandbox.dns["rebind.example.com"] = ["93.184.216.34"]
    ep, d = staged_one(client, org, session_factory, url="https://rebind.example.com/x")
    webhook_sandbox.dns["rebind.example.com"] = ["169.254.169.254"]
    assert deliver(session_factory, d.id) == "failed"
    assert webhook_sandbox.requests == []
    d = one(session_factory, WebhookDeliveryORM, WebhookDeliveryORM.id == d.id)
    assert d.error_code == "invalid_webhook_url" and d.next_attempt_at is None and d.attempts == 1


def test_send_pins_validated_ip_with_original_host_and_sni(client, org, session_factory, webhook_sandbox):
    webhook_sandbox.dns["pin.example.com"] = ["93.184.216.34"]
    ep, d = staged_one(client, org, session_factory, url="https://pin.example.com:8443/in?x=1")
    assert deliver(session_factory, d.id) == "delivered"
    [req] = webhook_sandbox.requests
    assert req.url.host == "93.184.216.34" and req.url.port == 8443 and req.url.path == "/in"
    assert req.url.query == b"x=1"
    assert req.headers["host"] == "pin.example.com:8443"
    assert req.extensions.get("sni_hostname") == "pin.example.com"


def test_redirect_not_followed_and_fails(client, org, session_factory, webhook_sandbox):
    webhook_sandbox.handler = lambda req: httpx.Response(302, headers={"Location": "http://169.254.169.254/"})
    ep, d = staged_one(client, org, session_factory)
    assert deliver(session_factory, d.id) == "failed"
    assert len(webhook_sandbox.requests) == 1
    d = one(session_factory, WebhookDeliveryORM, WebhookDeliveryORM.id == d.id)
    assert d.error_code == "redirect_not_followed" and d.response_status == 302


def test_response_read_and_stored_with_limits(client, org, session_factory, webhook_sandbox):
    webhook_sandbox.handler = lambda req: httpx.Response(200, content=b"x" * (300 * 1024))
    ep, d = staged_one(client, org, session_factory)
    assert deliver(session_factory, d.id) == "delivered"
    d = one(session_factory, WebhookDeliveryORM, WebhookDeliveryORM.id == d.id)
    assert len(d.response_body) == wp.RESPONSE_STORE_MAX
    [a] = attempts(session_factory, d.id)
    assert len(a.response_excerpt) == wp.RESPONSE_STORE_MAX and a.response_status == 200


def test_limits_endpoint_count_and_description(client, org):
    for i in range(wp.MAX_ENDPOINTS):
        endpoint(client, org["h"], url=f"https://h{i}.example.com/x")
    r = client.post("/webhooks/endpoints", json={"url": URL, "events": ["ticket.created"]}, headers=org["h"])
    assert r.status_code == 409 and code(r) == "webhook_endpoint_limit_reached"
    # deleting one frees a slot
    first = client.get("/webhooks/endpoints", headers=org["h"]).json()[0]
    assert client.delete(f"/webhooks/endpoints/{first['id']}", headers=org["h"]).status_code == 204
    endpoint(client, org["h"])
    r = client.patch(f"/webhooks/endpoints/{client.get('/webhooks/endpoints', headers=org['h']).json()[0]['id']}",
                     json={"description": "d" * 201}, headers=org["h"])
    assert r.status_code == 422 and code(r) == "invalid_webhook_description"


# ── Stage 3: events, payload, environments ───────────────────────────────────

@pytest.mark.parametrize("events,expected", [
    (["ticket.nope"], "invalid_webhook_event"),
    (["ticket.created", "ticket.created"], "invalid_webhook_event"),
    (["webhook.test"], "invalid_webhook_event"),
    (["ai.action_suggested"], "invalid_webhook_event"),
    ([], "webhook_events_required"),
])
def test_event_validation(client, org, events, expected):
    r = client.post("/webhooks/endpoints", json={"url": URL, "events": events}, headers=org["h"])
    assert r.status_code == 422 and code(r) == expected


def test_event_catalog_endpoint(client, org):
    r = client.get("/webhooks/events", headers=org["h"])
    assert r.status_code == 200
    assert r.json()["events"] == list(wp.EVENT_CATALOG) and "webhook.test" not in r.json()["events"]


def test_environment_routing(client, org, session_factory):
    prod = endpoint(client, org["h"], url="https://p.example.com/x", environment="production")
    test = endpoint(client, org["h"], url="https://t.example.com/x", environment="test")
    both = endpoint(client, org["h"], url="https://a.example.com/x", environment="all")
    ticket(client, org["h"])  # portal → production
    r = client.post("/api-keys", json={"name": "t", "environment": "test", "scopes": ["tickets:write"]}, headers=org["h"])
    key = r.json()["key"]
    r = client.post("/v1/tickets", json={"title": "From test key", "message": "m"}, headers={"X-API-Key": key})
    assert r.status_code == 201, r.text
    got = {ep["id"]: [d.payload["environment"] for d in deliveries(session_factory, ep["id"])]
           for ep in (prod, test, both)}
    assert got[prod["id"]] == ["production"]
    assert got[test["id"]] == ["test"]
    assert sorted(got[both["id"]]) == ["production", "test"]


def test_payload_v1_with_legacy_keys_and_no_personal_data(client, org, session_factory):
    ep1 = endpoint(client, org["h"], url="https://one.example.com/x")
    ep2 = endpoint(client, org["h"], url="https://two.example.com/x")
    t = ticket(client, org["h"])
    [d1] = deliveries(session_factory, ep1["id"])
    [d2] = deliveries(session_factory, ep2["id"])
    p = d1.payload
    assert p["type"] == "ticket.created" and p["api_version"] == wp.API_VERSION
    assert p["id"].startswith("EVT-") and p["id"] == d1.event_id == d2.event_id == d2.payload["id"]
    assert p["organization_id"] == org["id"] and p["environment"] == "production"
    assert p["created_at"].endswith("Z")
    snap = p["data"]["ticket"]
    assert set(snap) == {"id", "title", "status", "priority", "category", "source", "environment", "customer_id",
                         "assignee_id", "sla_due_at", "created_at", "updated_at", "resolved_at", "closed_at"}
    assert snap["id"] == t["id"] and p["data"]["changes"] == {}
    # legacy keys
    assert p["event"] == "ticket.created" and p["ticket_id"] == t["id"] and p["status"] == "open"
    body = json.dumps(p)
    assert "Broken" not in body and "@" not in body  # no message bodies, no emails


def test_specific_events_fire_next_to_ticket_updated(client, org, session_factory):
    ep = endpoint(client, org["h"], events=wp.EVENT_CATALOG)
    t = ticket(client, org["h"])
    client.post(f"/tickets/{t['id']}/assign", json={"assignee_id": org["dev_id"]}, headers=org["h"])
    client.post(f"/tickets/{t['id']}/escalate", headers=org["h"])
    client.post(f"/tickets/{t['id']}/resolve", headers=org["h"])
    client.post(f"/tickets/{t['id']}/reopen", headers=org["h"])
    client.post(f"/tickets/{t['id']}/close", headers=org["h"])
    types = [d.event_type for d in deliveries(session_factory, ep["id"])]
    assert types == [
        "ticket.created",
        "ticket.updated", "ticket.assigned",
        "ticket.updated", "ticket.escalated",
        "ticket.resolved",
        "ticket.updated", "ticket.reopened",
        "ticket.updated", "ticket.closed",
    ], types
    by_type = {d.event_type: d for d in deliveries(session_factory, ep["id"])}
    assert by_type["ticket.assigned"].payload["data"]["changes"] == {"assignee_id": {"from": None, "to": org["dev_id"]}}
    assert by_type["ticket.escalated"].payload["data"]["changes"]["priority"]["from"] == "medium"
    assert by_type["ticket.closed"].payload["data"]["changes"] == {"status": {"from": "open", "to": "closed"}}
    # one event id per event, distinct between events
    assert len({d.event_id for d in deliveries(session_factory, ep["id"])}) == len(types)


def test_ticket_field_update_carries_changes(client, org, session_factory):
    ep = endpoint(client, org["h"], events=["ticket.updated"])
    t = ticket(client, org["h"])
    client.patch(f"/tickets/{t['id']}", json={"priority": "high"}, headers=org["h"])
    [d] = deliveries(session_factory, ep["id"])
    assert d.payload["data"]["changes"] == {"priority": {"from": "medium", "to": "high"}}
    assert d.payload["priority"] == "high" and d.payload["change"] == "fields"  # legacy keys


def test_oversized_payload_recorded_failed_not_sent(client, org, session_factory, webhook_sandbox, monkeypatch):
    monkeypatch.setattr(wp, "PAYLOAD_MAX_BYTES", 200)
    ep = endpoint(client, org["h"])
    ticket(client, org["h"])
    [d] = deliveries(session_factory, ep["id"])
    assert d.status == "failed" and d.error_code == "payload_too_large" and d.completed_at is not None
    assert webhook_sandbox.queued == [] and webhook_sandbox.requests == []
    r = client.post(f"/webhooks/deliveries/{d.id}/retry", headers=org["h"])
    assert r.status_code == 409 and code(r) == "delivery_not_retryable"


# ── Stage 4: signatures and secrets ──────────────────────────────────────────

def test_headers_and_signatures(client, org, session_factory, webhook_sandbox):
    ep, d = staged_one(client, org, session_factory)
    secret = ep["secret"]
    assert secret.startswith("whsec_")
    assert deliver(session_factory, d.id) == "delivered"
    [req] = webhook_sandbox.requests
    body = req.content
    h = req.headers
    assert h["x-relayai-event"] == "ticket.created"
    assert h["x-relayai-event-id"] == d.event_id and h["x-relayai-delivery-id"] == d.id
    assert h["x-relayai-attempt"] == "1"
    ts = int(h["x-relayai-timestamp"])
    sig = h["x-relayai-signature-v2"]
    assert sig.startswith(f"t={ts},v1=") and sig.count("v1=") == 1
    assert ws.verify_signature_v2(secret, sig, body, now=ts)
    assert not ws.verify_signature_v2(secret, sig, body, now=ts + 301)  # replay window
    assert not ws.verify_signature_v2(secret, sig, body + b" ", now=ts)
    expected_v1 = hmac.new(secret.encode(), f"{ts}.".encode() + body, hashlib.sha256).hexdigest()
    assert sig == f"t={ts},v1={expected_v1}"
    # legacy header unchanged: sha256=HMAC(body)
    assert h["x-relayai-signature"] == "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    assert json.loads(body)["id"] == d.event_id


def test_secret_encrypted_and_never_returned(client, org, session_factory):
    ep = endpoint(client, org["h"])
    row = one(session_factory, WebhookEndpointORM, WebhookEndpointORM.id == ep["id"])
    assert row.secret_encrypted and ep["secret"] not in row.secret_encrypted
    assert decrypt_webhook_secret(row.secret_encrypted) == ep["secret"]
    assert "secret" not in client.get(f"/webhooks/endpoints/{ep['id']}", headers=org["h"]).json()
    assert all("secret" not in e for e in client.get("/webhooks/endpoints", headers=org["h"]).json())
    # the email-token key can't decrypt it (separate HKDF label)
    from app.core.encrypt import decrypt_token
    with pytest.raises(Exception):
        decrypt_token(row.secret_encrypted)


def test_rotation_overlap_then_only_new(client, org, session_factory, webhook_sandbox):
    ep = endpoint(client, org["h"])
    old = ep["secret"]
    r = client.post(f"/webhooks/endpoints/{ep['id']}/rotate-secret", headers=org["h"])
    assert r.status_code == 200
    new = r.json()["secret"]
    assert new.startswith("whsec_") and new != old and r.json()["previous_secret_expires_at"]
    audit = rows(session_factory, AuditLogORM, AuditLogORM.action == "webhook.secret_rotated")
    assert len(audit) == 1 and old not in json.dumps(audit[0].metadata_json if hasattr(audit[0], "metadata_json") else "")
    ticket(client, org["h"])
    ticket(client, org["h"])
    d1, d2 = deliveries(session_factory, ep["id"])
    deliver(session_factory, d1.id)
    sig = webhook_sandbox.requests[-1].headers["x-relayai-signature-v2"]
    body = webhook_sandbox.requests[-1].content
    ts = int(sig.split(",")[0][2:])
    v1s = [p[3:] for p in sig.split(",")[1:]]
    assert len(v1s) == 2
    assert v1s[0] == hmac.new(new.encode(), f"{ts}.".encode() + body, hashlib.sha256).hexdigest()
    assert v1s[1] == hmac.new(old.encode(), f"{ts}.".encode() + body, hashlib.sha256).hexdigest()
    later = utc_now() + timedelta(hours=25)
    assert deliver(session_factory, d2.id, now=later) == "delivered"
    sig = webhook_sandbox.requests[-1].headers["x-relayai-signature-v2"]
    assert sig.count("v1=") == 1 and ws.verify_signature_v2(new, sig, webhook_sandbox.requests[-1].content,
                                                            now=int(sig.split(",")[0][2:]))
    maintenance(session_factory, later)
    row = one(session_factory, WebhookEndpointORM, WebhookEndpointORM.id == ep["id"])
    assert row.previous_secret_encrypted is None


# ── Stage 5: delivery, retries, claim, maintenance ──────────────────────────

def test_2xx_delivered_and_endpoint_stats(client, org, session_factory):
    ep, d = staged_one(client, org, session_factory)
    assert deliver(session_factory, d.id) == "delivered"
    d = one(session_factory, WebhookDeliveryORM, WebhookDeliveryORM.id == d.id)
    assert d.status == "delivered" and d.attempts == 1 and d.completed_at and d.next_attempt_at is None
    [a] = attempts(session_factory, d.id)
    assert a.attempt == 1 and a.response_status == 200 and a.duration_ms is not None
    e = client.get(f"/webhooks/endpoints/{ep['id']}", headers=org["h"]).json()
    assert e["last_success_at"] and e["last_delivery_at"] and e["consecutive_failures"] == 0
    assert deliver(session_factory, d.id) == "skipped"  # never twice


@pytest.mark.parametrize("respond,err", [
    (lambda req: httpx.Response(500), "http_error"),
    (lambda req: httpx.Response(503), "http_error"),
    (lambda req: httpx.Response(408), "http_error"),
    ("timeout", "timeout"),
    ("connect", "connection_error"),
])
def test_retryable_failures_scheduled(client, org, session_factory, webhook_sandbox, respond, err):
    def handler(req):
        if respond == "timeout":
            raise httpx.ReadTimeout("slow", request=req)
        if respond == "connect":
            raise httpx.ConnectError("refused", request=req)
        return respond(req)
    webhook_sandbox.handler = handler
    ep, d = staged_one(client, org, session_factory)
    now = utc_now()
    assert deliver(session_factory, d.id, now) == "retrying"
    d = one(session_factory, WebhookDeliveryORM, WebhookDeliveryORM.id == d.id)
    assert d.error_code == err and d.next_attempt_at == now + timedelta(seconds=60)
    assert (d.id, 60) in webhook_sandbox.queued  # explicit countdown
    assert deliver(session_factory, d.id, now + timedelta(seconds=30)) == "skipped"  # not due yet


def test_429_retry_after_honoured_up_to_one_hour(client, org, session_factory, webhook_sandbox):
    after = {"v": "120"}
    webhook_sandbox.handler = lambda req: httpx.Response(429, headers={"Retry-After": after["v"]})
    ep = endpoint(client, org["h"])
    ticket(client, org["h"])
    ticket(client, org["h"])
    d1, d2 = deliveries(session_factory, ep["id"])
    now = utc_now()
    deliver(session_factory, d1.id, now)
    assert one(session_factory, WebhookDeliveryORM, WebhookDeliveryORM.id == d1.id).next_attempt_at == now + timedelta(seconds=120)
    after["v"] = "999999"
    deliver(session_factory, d2.id, now)
    assert one(session_factory, WebhookDeliveryORM, WebhookDeliveryORM.id == d2.id).next_attempt_at == now + timedelta(hours=1)


@pytest.mark.parametrize("status", [400, 401, 404, 410, 301])
def test_non_retryable_fail_immediately(client, org, session_factory, webhook_sandbox, status):
    webhook_sandbox.handler = lambda req: httpx.Response(status)
    ep, d = staged_one(client, org, session_factory)
    assert deliver(session_factory, d.id) == "failed"
    d = one(session_factory, WebhookDeliveryORM, WebhookDeliveryORM.id == d.id)
    assert d.attempts == 1 and d.next_attempt_at is None and d.response_status == status


def test_eight_attempts_on_schedule_then_failed(client, org, session_factory, webhook_sandbox):
    webhook_sandbox.handler = lambda req: httpx.Response(500)
    ep, d = staged_one(client, org, session_factory)
    now = utc_now()
    waits = []
    for n in range(1, 9):
        out = deliver(session_factory, d.id, now)
        row = one(session_factory, WebhookDeliveryORM, WebhookDeliveryORM.id == d.id)
        if n < 8:
            assert out == "retrying"
            waits.append(int((row.next_attempt_at - now).total_seconds()))
            now = row.next_attempt_at
        else:
            assert out == "failed" and row.completed_at is not None
    assert waits == [60, 300, 1800, 7200, 21600, 43200, 86400]
    assert [r.headers["x-relayai-attempt"] for r in webhook_sandbox.requests] == [str(i) for i in range(1, 9)]
    assert len({r.headers["x-relayai-delivery-id"] for r in webhook_sandbox.requests}) == 1
    assert len({r.headers["x-relayai-event-id"] for r in webhook_sandbox.requests}) == 1
    assert [a.attempt for a in attempts(session_factory, d.id)] == list(range(1, 9))


def test_duplicate_task_cannot_double_send(client, org, session_factory, webhook_sandbox):
    ep, d = staged_one(client, org, session_factory)
    inner = []

    async def handler(req):
        # A second copy of the task runs while the first is mid-request.
        async with session_factory() as db:
            inner.append(await ws.deliver_webhook(db, d.id))
        return httpx.Response(200)
    webhook_sandbox.handler = handler
    assert deliver(session_factory, d.id) == "delivered"
    assert inner == ["skipped"] and len(webhook_sandbox.requests) == 1


def test_lost_celery_message_picked_up_by_maintenance(client, org, session_factory, webhook_sandbox):
    ep, d = staged_one(client, org, session_factory)
    assert webhook_sandbox.requests == []
    out = maintenance(session_factory, utc_now() + timedelta(seconds=10))
    assert out["dispatched"] == 0  # grace period: the queued message may still arrive
    out = maintenance(session_factory, utc_now() + timedelta(minutes=2))
    assert out["dispatched"] == 1
    assert one(session_factory, WebhookDeliveryORM, WebhookDeliveryORM.id == d.id).status == "delivered"
    assert len(webhook_sandbox.requests) == 1


def test_stale_delivering_reset(client, org, session_factory):
    ep, d = staged_one(client, org, session_factory)
    exec_sql(session_factory, update(WebhookDeliveryORM).where(WebhookDeliveryORM.id == d.id).values(
        status="delivering", attempts=1, last_attempt_at=utc_now() - timedelta(minutes=5)))
    out = maintenance(session_factory)
    assert out["stale_claims"] == 1
    row = one(session_factory, WebhookDeliveryORM, WebhookDeliveryORM.id == d.id)
    assert row.status == "retrying" and row.error_code == "worker_lost"
    assert [a.error_code for a in attempts(session_factory, d.id)] == ["worker_lost"]
    # a recent claim is left alone
    exec_sql(session_factory, update(WebhookDeliveryORM).where(WebhookDeliveryORM.id == d.id).values(
        status="delivering", attempts=2, last_attempt_at=utc_now()))
    assert maintenance(session_factory)["stale_claims"] == 0


def test_test_action_queues_and_does_not_send_inline(client, org, session_factory, webhook_sandbox):
    ep = endpoint(client, org["h"])
    r = client.post(f"/webhooks/endpoints/{ep['id']}/test", headers=org["h"])
    assert r.status_code == 202 and r.json()["status"] == "pending"
    assert webhook_sandbox.requests == [] and webhook_sandbox.queued[-1][0] == r.json()["delivery_id"]
    d = one(session_factory, WebhookDeliveryORM, WebhookDeliveryORM.id == r.json()["delivery_id"])
    assert d.event_type == "webhook.test" and d.payload["type"] == "webhook.test"
    assert deliver(session_factory, d.id) == "delivered"
    # URL re-validated on test
    webhook_sandbox.dns["hooks.example.com"] = ["10.0.0.1"]
    r = client.post(f"/webhooks/endpoints/{ep['id']}/test", headers=org["h"])
    assert r.status_code == 422 and reason(r) == "resolves_to_private"


def test_inline_send_only_in_development_without_celery(client, org, session_factory, webhook_sandbox, monkeypatch):
    monkeypatch.setattr(settings, "ENVIRONMENT", "development")
    ep = endpoint(client, org["h"])
    r = client.post(f"/webhooks/endpoints/{ep['id']}/test", headers=org["h"])
    assert r.status_code == 202 and r.json()["status"] == "delivered"
    assert len(webhook_sandbox.requests) == 1


# ── Stage 5/6: lifecycle ─────────────────────────────────────────────────────

def test_pause_cancels_pending_and_stops_new_deliveries_resume_revalidates(client, org, session_factory, webhook_sandbox):
    ep, d = staged_one(client, org, session_factory)
    r = client.post(f"/webhooks/endpoints/{ep['id']}/pause", headers=org["h"])
    assert r.status_code == 200 and r.json()["status"] == "paused" and r.json()["is_active"] is False
    row = one(session_factory, WebhookDeliveryORM, WebhookDeliveryORM.id == d.id)
    assert row.status == "canceled" and row.error_code == "endpoint_paused"
    ticket(client, org["h"])
    assert len(deliveries(session_factory, ep["id"])) == 1
    webhook_sandbox.dns["hooks.example.com"] = ["192.168.1.1"]
    r = client.post(f"/webhooks/endpoints/{ep['id']}/resume", headers=org["h"])
    assert r.status_code == 422 and reason(r) == "resolves_to_private"
    assert client.get(f"/webhooks/endpoints/{ep['id']}", headers=org["h"]).json()["status"] == "paused"
    webhook_sandbox.dns.pop("hooks.example.com")
    r = client.post(f"/webhooks/endpoints/{ep['id']}/resume", headers=org["h"])
    assert r.status_code == 200 and r.json()["status"] == "active" and r.json()["is_active"] is True
    ticket(client, org["h"])
    assert len(deliveries(session_factory, ep["id"])) == 2


def test_delivery_for_paused_endpoint_is_canceled_at_send(client, org, session_factory, webhook_sandbox):
    ep, d = staged_one(client, org, session_factory)
    exec_sql(session_factory, update(WebhookEndpointORM).where(WebhookEndpointORM.id == ep["id"]).values(
        status="paused", is_active=False))
    assert deliver(session_factory, d.id) == "canceled"
    assert webhook_sandbox.requests == []
    assert one(session_factory, WebhookDeliveryORM, WebhookDeliveryORM.id == d.id).error_code == "endpoint_paused"


def test_auto_disable_after_three_days_and_twenty_failures(client, org, session_factory, webhook_sandbox):
    webhook_sandbox.handler = lambda req: httpx.Response(500)
    ep = endpoint(client, org["h"])
    ticket(client, org["h"])
    ticket(client, org["h"])
    d1, d2 = deliveries(session_factory, ep["id"])
    # 19 failures but only for 1 day: not disabled
    exec_sql(session_factory, update(WebhookEndpointORM).where(WebhookEndpointORM.id == ep["id"]).values(
        consecutive_failures=19, failing_since=utc_now() - timedelta(days=1)))
    deliver(session_factory, d1.id)
    assert one(session_factory, WebhookEndpointORM, WebhookEndpointORM.id == ep["id"]).status == "active"
    # failing for 4 days, 20+ failures: disabled
    exec_sql(session_factory, update(WebhookEndpointORM).where(WebhookEndpointORM.id == ep["id"]).values(
        failing_since=utc_now() - timedelta(days=4)))
    assert deliver(session_factory, d2.id) == "retrying"
    row = one(session_factory, WebhookEndpointORM, WebhookEndpointORM.id == ep["id"])
    assert row.status == "disabled" and row.is_active is False and row.disabled_at is not None
    assert {d.status for d in deliveries(session_factory, ep["id"])} == {"canceled"}
    assert {d.error_code for d in deliveries(session_factory, ep["id"])} == {"endpoint_disabled"}
    assert len(rows(session_factory, AuditLogORM, AuditLogORM.action == "webhook.endpoint_disabled")) == 1
    [n] = rows(session_factory, NotificationORM, NotificationORM.type == "webhook_endpoint_disabled")
    assert n.organization_id == org["id"]
    # resume re-enables and resets the counters
    webhook_sandbox.handler = None
    r = client.post(f"/webhooks/endpoints/{ep['id']}/resume", headers=org["h"])
    assert r.json()["status"] == "active" and r.json()["consecutive_failures"] == 0
    # a success resets the streak
    ticket(client, org["h"])
    d3 = deliveries(session_factory, ep["id"])[-1]
    assert deliver(session_factory, d3.id) == "delivered"


def test_disabled_endpoint_cannot_be_paused(client, org, session_factory):
    ep = endpoint(client, org["h"])
    exec_sql(session_factory, update(WebhookEndpointORM).where(WebhookEndpointORM.id == ep["id"]).values(
        status="disabled", is_active=False))
    r = client.post(f"/webhooks/endpoints/{ep['id']}/pause", headers=org["h"])
    assert r.status_code == 409 and code(r) == "webhook_endpoint_not_active"
    r = client.post(f"/webhooks/endpoints/{ep['id']}/test", headers=org["h"])
    assert r.status_code == 409


def test_delete_with_history_soft_deletes(client, org, session_factory):
    ep, d = staged_one(client, org, session_factory)
    ticket(client, org["h"])
    deliver(session_factory, d.id)
    assert client.delete(f"/webhooks/endpoints/{ep['id']}", headers=org["h"]).status_code == 204
    assert client.delete(f"/webhooks/endpoints/{ep['id']}", headers=org["h"]).status_code == 204  # repeat
    row = one(session_factory, WebhookEndpointORM, WebhookEndpointORM.id == ep["id"])
    assert row.status == "deleted" and row.secret_encrypted is None and row.deleted_at is not None
    assert client.get(f"/webhooks/endpoints/{ep['id']}", headers=org["h"]).status_code == 404
    assert client.get("/webhooks/endpoints", headers=org["h"]).json() == []
    statuses = sorted((x.status, x.error_code) for x in deliveries(session_factory, ep["id"]))
    assert statuses == [("canceled", "endpoint_deleted"), ("delivered", None)]
    hist = client.get(f"/webhooks/deliveries?endpoint_id={ep['id']}", headers=org["h"]).json()
    assert hist["total"] == 2  # history kept
    r = client.patch(f"/webhooks/endpoints/{ep['id']}", json={"description": "x"}, headers=org["h"])
    assert r.status_code == 404 and code(r) == "webhook_endpoint_not_found"


def test_patch_endpoint(client, org, webhook_sandbox):
    ep = endpoint(client, org["h"])
    r = client.patch(f"/webhooks/endpoints/{ep['id']}", json={
        "url": "https://new.example.com/h", "events": ["ticket.closed", "ticket.created"],
        "description": " Primary ", "environment": "all",
    }, headers=org["h"])
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["url"] == "https://new.example.com/h" and out["events"] == ["ticket.closed", "ticket.created"]
    assert out["description"] == "Primary" and out["environment"] == "all" and "secret" not in out
    webhook_sandbox.dns["evil.example.com"] = ["127.0.0.1"]
    r = client.patch(f"/webhooks/endpoints/{ep['id']}", json={"url": "https://evil.example.com/"}, headers=org["h"])
    assert r.status_code == 422 and reason(r) == "resolves_to_private"
    r = client.patch(f"/webhooks/endpoints/{ep['id']}", json={"events": []}, headers=org["h"])
    assert r.status_code == 422 and code(r) == "webhook_events_required"
    r = client.patch(f"/webhooks/endpoints/{ep['id']}", json={"environment": "staging"}, headers=org["h"])
    assert r.status_code == 422 and code(r) == "validation_error"


def test_manual_retry_rules(client, org, session_factory, webhook_sandbox):
    webhook_sandbox.handler = lambda req: httpx.Response(400)
    ep, d = staged_one(client, org, session_factory)
    r = client.post(f"/webhooks/deliveries/{d.id}/retry", headers=org["h"])
    assert r.status_code == 409 and code(r) == "delivery_not_retryable"  # still pending
    deliver(session_factory, d.id)
    webhook_sandbox.handler = lambda req: httpx.Response(500)
    r = client.post(f"/webhooks/deliveries/{d.id}/retry", headers=org["h"])
    assert r.status_code == 202, r.text
    assert r.json()["status"] == "retrying" and r.json()["max_attempts"] == 1 + wp.MANUAL_RETRY_ATTEMPTS
    now = utc_now()
    outs = []
    for _ in range(3):
        outs.append(deliver(session_factory, d.id, now))
        row = one(session_factory, WebhookDeliveryORM, WebhookDeliveryORM.id == d.id)
        now = row.next_attempt_at or now
    assert outs == ["retrying", "retrying", "failed"]
    sent = webhook_sandbox.requests
    assert [r.headers["x-relayai-attempt"] for r in sent] == ["1", "2", "3", "4"]
    assert {r.headers["x-relayai-event-id"] for r in sent} == {d.event_id}
    assert {r.headers["x-relayai-delivery-id"] for r in sent} == {d.id}
    # delivered → not retryable; deleted endpoint → not retryable
    webhook_sandbox.handler = None
    client.post(f"/webhooks/deliveries/{d.id}/retry", headers=org["h"])
    deliver(session_factory, d.id)
    r = client.post(f"/webhooks/deliveries/{d.id}/retry", headers=org["h"])
    assert r.status_code == 409 and r.json()["detail"]["reason"] == "status"
    ticket(client, org["h"])
    d2 = deliveries(session_factory, ep["id"])[-1]
    client.delete(f"/webhooks/endpoints/{ep['id']}", headers=org["h"])
    r = client.post(f"/webhooks/deliveries/{d2.id}/retry", headers=org["h"])
    assert r.status_code == 409 and r.json()["detail"]["reason"] == "endpoint_deleted"


def test_suspended_organization_waits_then_cancels_after_72h(client, org, session_factory, webhook_sandbox):
    ep, d = staged_one(client, org, session_factory)
    exec_sql(session_factory, update(OrganizationORM).where(OrganizationORM.id == org["id"]).values(status="suspended"))
    now = utc_now()
    assert deliver(session_factory, d.id, now) == "waiting"
    assert webhook_sandbox.requests == []
    row = one(session_factory, WebhookDeliveryORM, WebhookDeliveryORM.id == d.id)
    assert row.status == "pending" and row.attempts == 0 and row.next_attempt_at > now
    out = maintenance(session_factory, now + timedelta(hours=73))
    assert out["inactive_organizations"] == 1
    row = one(session_factory, WebhookDeliveryORM, WebhookDeliveryORM.id == d.id)
    assert row.status == "canceled" and row.error_code == "organization_inactive"
    assert webhook_sandbox.requests == []


def test_closure_purge_removes_webhooks(client, org, other, session_factory):
    ep, d = staged_one(client, org, session_factory)
    deliver(session_factory, d.id)
    keep = endpoint(client, other["h"])
    old = utc_now() - timedelta(days=31)
    exec_sql(session_factory, update(OrganizationORM).where(OrganizationORM.id == org["id"]).values(
        status="closed", suspended_at=old, closure_requested_at=old, closed_at=old))  # doc 20

    async def _go():
        async with session_factory() as db:
            return await ws.purge_closed_organizations(db)
    summary = run(_go())
    assert summary == {"organizations": 1, "endpoints": 1, "deliveries": 1}
    assert rows(session_factory, WebhookEndpointORM, WebhookEndpointORM.organization_id == org["id"]) == []
    assert rows(session_factory, WebhookDeliveryORM, WebhookDeliveryORM.endpoint_id == ep["id"]) == []
    assert rows(session_factory, WebhookDeliveryAttemptORM, WebhookDeliveryAttemptORM.delivery_id == d.id) == []
    assert len(rows(session_factory, WebhookEndpointORM, WebhookEndpointORM.id == keep["id"])) == 1


# ── Stage 6: history ─────────────────────────────────────────────────────────

def test_delivery_history_pagination_filters_and_detail(client, org, session_factory, webhook_sandbox):
    ep1 = endpoint(client, org["h"], url="https://one.example.com/x", events=["ticket.created", "ticket.updated"])
    ep2 = endpoint(client, org["h"], url="https://two.example.com/x")
    t = ticket(client, org["h"])
    for _ in range(4):
        ticket(client, org["h"])
    client.patch(f"/tickets/{t['id']}", json={"priority": "high"}, headers=org["h"])
    r = client.get("/webhooks/deliveries?page_size=4", headers=org["h"]).json()
    assert r["total"] == 11 and r["pages"] == 3 and len(r["items"]) == 4 and r["page"] == 1
    assert r["items"][0]["event_type"] == "ticket.updated"  # newest first
    r = client.get("/webhooks/deliveries?page=3&page_size=4", headers=org["h"]).json()
    assert len(r["items"]) == 3
    assert client.get(f"/webhooks/deliveries?endpoint_id={ep2['id']}", headers=org["h"]).json()["total"] == 5
    assert client.get("/webhooks/deliveries?event_type=ticket.updated", headers=org["h"]).json()["total"] == 1
    first = deliveries(session_factory, ep1["id"])[0]
    deliver(session_factory, first.id)
    assert client.get("/webhooks/deliveries?status=delivered", headers=org["h"]).json()["total"] == 1
    future = (utc_now() + timedelta(days=1)).isoformat()
    assert client.get(f"/webhooks/deliveries?created_from={future}", headers=org["h"]).json()["total"] == 0
    assert client.get(f"/webhooks/deliveries?created_to={future}", headers=org["h"]).json()["total"] == 11
    for bad in ("status=nope", "page_size=101", "page=0", "created_from=yesterday"):
        r = client.get(f"/webhooks/deliveries?{bad}", headers=org["h"])
        assert r.status_code == 422 and code(r) == "validation_error", bad
    detail = client.get(f"/webhooks/deliveries/{first.id}", headers=org["h"]).json()
    assert detail["payload"]["id"] == first.event_id and detail["event_id"] == first.event_id
    assert detail["attempt_history"][0]["attempt"] == 1 and detail["attempt_history"][0]["response_status"] == 200
    assert detail["error_code"] is None and detail["next_attempt_at"] is None


def test_retention_purges_old_history(client, org, session_factory):
    ep, d = staged_one(client, org, session_factory)
    deliver(session_factory, d.id)
    ticket(client, org["h"])
    recent = deliveries(session_factory, ep["id"])[-1]
    exec_sql(session_factory, update(WebhookDeliveryORM).where(WebhookDeliveryORM.id == d.id).values(
        created_at=utc_now() - timedelta(days=31)))
    out = maintenance(session_factory)
    assert out["retention"]["deliveries_deleted"] == 1
    assert rows(session_factory, WebhookDeliveryAttemptORM, WebhookDeliveryAttemptORM.delivery_id == d.id) == []
    assert [x.id for x in deliveries(session_factory, ep["id"])] == [recent.id]
    # a deleted endpoint is purged once its history is gone
    client.delete(f"/webhooks/endpoints/{ep['id']}", headers=org["h"])
    exec_sql(session_factory, update(WebhookDeliveryORM).where(WebhookDeliveryORM.id == recent.id).values(
        created_at=utc_now() - timedelta(days=31)))
    out = maintenance(session_factory)
    assert out["retention"] == {"deliveries_deleted": 1, "endpoints_deleted": 1}
    assert rows(session_factory, WebhookEndpointORM, WebhookEndpointORM.id == ep["id"]) == []


# ── Isolation and permissions ────────────────────────────────────────────────

def test_viewer_forbidden_developer_allowed(client, org):
    ep = endpoint(client, org["dev_h"])
    for method, path in [
        ("get", "/webhooks/endpoints"), ("post", "/webhooks/endpoints"), ("get", f"/webhooks/endpoints/{ep['id']}"),
        ("patch", f"/webhooks/endpoints/{ep['id']}"), ("post", f"/webhooks/endpoints/{ep['id']}/pause"),
        ("post", f"/webhooks/endpoints/{ep['id']}/resume"), ("post", f"/webhooks/endpoints/{ep['id']}/rotate-secret"),
        ("post", f"/webhooks/endpoints/{ep['id']}/test"), ("delete", f"/webhooks/endpoints/{ep['id']}"),
        ("get", "/webhooks/deliveries"), ("get", "/webhooks/events"),
    ]:
        kwargs = {"json": {"url": URL, "events": ["ticket.created"]}} if method in ("post", "patch") else {}
        r = getattr(client, method)(path, headers=org["viewer_h"], **kwargs)
        assert r.status_code == 403, (method, path, r.status_code)


def test_other_organization_gets_404_everywhere(client, org, other, session_factory):
    ep, d = staged_one(client, org, session_factory)
    deliver(session_factory, d.id)
    for method, path, body in [
        ("get", f"/webhooks/endpoints/{ep['id']}", None),
        ("patch", f"/webhooks/endpoints/{ep['id']}", {"description": "x"}),
        ("post", f"/webhooks/endpoints/{ep['id']}/pause", None),
        ("post", f"/webhooks/endpoints/{ep['id']}/resume", None),
        ("post", f"/webhooks/endpoints/{ep['id']}/rotate-secret", None),
        ("post", f"/webhooks/endpoints/{ep['id']}/test", None),
        ("delete", f"/webhooks/endpoints/{ep['id']}", None),
        ("get", f"/webhooks/deliveries/{d.id}", None),
        ("post", f"/webhooks/deliveries/{d.id}/retry", None),
    ]:
        kwargs = {"json": body} if body is not None else {}
        r = getattr(client, method)(path, headers=other["h"], **kwargs)
        assert r.status_code == 404, (method, path, r.status_code)
        assert code(r) in ("webhook_endpoint_not_found", "webhook_delivery_not_found")
    assert client.get("/webhooks/deliveries", headers=other["h"]).json()["total"] == 0
    assert client.get(f"/webhooks/deliveries?endpoint_id={ep['id']}", headers=other["h"]).json()["total"] == 0
    assert client.get("/webhooks/endpoints", headers=other["h"]).json() == []
    # nothing changed for the owner
    assert client.get(f"/webhooks/endpoints/{ep['id']}", headers=org["h"]).json()["status"] == "active"


# ── Ticket integration (doc 14 staging kept) ─────────────────────────────────

def test_rolled_back_ticket_change_creates_no_delivery(client, org, session_factory, monkeypatch):
    from app.services.ticket_service import core

    ep = endpoint(client, org["h"], events=wp.EVENT_CATALOG)

    def _boom(self, data):
        raise RuntimeError("fail before commit")
    monkeypatch.setattr(core.Effects, "broadcast", _boom)
    r = client.post("/tickets", json={"title": "t", "message": "m"}, headers=org["h"])
    assert r.status_code == 500
    assert deliveries(session_factory, ep["id"]) == []


def test_committed_change_dispatched_after_commit(client, org, session_factory, webhook_sandbox):
    ep = endpoint(client, org["h"])
    t = ticket(client, org["h"])
    [d] = deliveries(session_factory, ep["id"])
    assert webhook_sandbox.queued == [(d.id, None)] and d.payload["ticket_id"] == t["id"]
