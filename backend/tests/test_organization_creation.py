"""Organization creation: safe names, escaped emails, audit trail, clean-up of
abandoned signups, read-only region and the company name in /auth/me."""
import asyncio
from datetime import timedelta

import pytest
from sqlalchemy import select

from app.models.base import utc_now

PW = "Password123!"


def _signup(client, org_name: str, email: str, name: str = "Owner"):
    return client.post("/organizations", json={
        "org_name": org_name, "admin_email": email, "admin_name": name, "password": PW})


def _bearer(body: dict) -> dict:
    return {"Authorization": f"Bearer {body['access_token']}"}


def _db(session_factory, fn):
    async def _go():
        async with session_factory() as db:
            result = await fn(db)
            await db.commit()
            return result
    return asyncio.run(_go())


# ── Company and person names ─────────────────────────────────────────────────

@pytest.mark.parametrize("bad", [
    "<b>Acme</b>",
    "Acme <a href=x>",
    "Visit https://evil.example",
    "www.evil.example",
    "RelayAI Security Team",
    "Relay-AI Support",
    "relay ai",
    "Acme\u200bCorp",       # zero-width space
    "Acme\u202eproC",       # right-to-left override
    "Acme\x00",
    "!!! ---",
])
def test_unsafe_company_names_are_refused_on_the_field(client, bad):
    resp = _signup(client, bad, "owner@badname.example.com")
    assert resp.status_code == 422, (bad, resp.text)
    detail = resp.json()["detail"]
    assert detail["code"] == "invalid_organization_name"
    assert "org_name" in detail["field_errors"]


@pytest.mark.parametrize("good", [
    "Booking.com", "O'Brien & Sons", "Café Zürich", "株式会社テスト", "3M", "AT&T (EMEA)", "Acme 🚀",
])
def test_ordinary_company_names_are_accepted(client, good):
    email = f"owner{abs(hash(good))}@goodname.example.com"
    resp = _signup(client, good, email)
    assert resp.status_code == 201, (good, resp.text)


@pytest.mark.parametrize("bad", ["<script>x</script>", "Bob http://x.example", "Bob\u200b", "..."])
def test_unsafe_person_names_are_refused(client, bad):
    resp = _signup(client, "Person Rules", "owner@personrules.example.com", name=bad)
    assert resp.status_code == 422, (bad, resp.text)
    assert "admin_name" in resp.json()["detail"]["field_errors"]


def test_person_names_with_accents_are_accepted(client):
    assert _signup(client, "Accents", "jose@accents.example.com", name="José María Núñez").status_code == 201


def test_rename_applies_the_same_rules(client):
    body = _signup(client, "Rename Rules", "owner@renamerules.example.com").json()
    resp = client.patch("/settings/workspace", json={"name": "RelayAI Billing"}, headers=_bearer(body))
    assert resp.status_code == 422
    assert resp.json()["detail"]["field_errors"]["name"]
    ok = client.patch("/settings/workspace", json={"name": "Rename Rules Ltd"}, headers=_bearer(body))
    assert ok.status_code == 200 and ok.json()["name"] == "Rename Rules Ltd"


# ── Invitation email ─────────────────────────────────────────────────────────

def test_invitation_email_escapes_customer_text(monkeypatch):
    """Names typed by customers (or legacy rows saved before the rules) never become markup."""
    from app.services import email_sender

    sent: list[tuple[str, str, str]] = []
    monkeypatch.setattr(email_sender, "send_email", lambda to, subject, html: sent.append((to, subject, html)) or True)
    email_sender.send_invitation_email(
        to="new@example.com",
        org_name='Acme <a href="https://evil.example">Reset password</a>',
        inviter_name="<img src=x onerror=alert(1)>",
        role="admin",
        plain_token='tok"en',
        base_url="https://app.example",
    )
    _, _, html = sent[0]
    assert "<a href=\"https://evil.example\">" not in html
    assert "&lt;a href=&quot;https://evil.example&quot;&gt;" in html
    assert "<img" not in html and "&lt;img src=x onerror=alert(1)&gt;" in html
    assert 'href="https://app.example/accept-invite?token=tok&quot;en"' in html


# ── Audit trail ──────────────────────────────────────────────────────────────

def test_organization_creation_is_audited(client, session_factory):
    from app.models.audit import AuditLogORM

    body = _signup(client, "Audited Co", "owner@audited.example.com").json()

    async def _q(db):
        return (await db.execute(select(AuditLogORM).where(
            AuditLogORM.organization_id == body["organization_id"],
            AuditLogORM.action == "organization.created"))).scalars().all()
    rows = _db(session_factory, _q)
    assert len(rows) == 1
    row = rows[0]
    assert row.actor_user_id == body["user_id"]
    assert row.resource_id == body["organization_id"]
    meta = row.metadata_json
    assert meta["name"] == "Audited Co" and meta["slug"] == "audited-co" and meta["plan"] == "starter"
    assert "ip" in meta and "user_agent" in meta
    assert not any("password" in k or "token" in k for k in meta)


def test_failed_signup_leaves_no_audit_row(client, session_factory):
    from app.models.audit import AuditLogORM

    assert _signup(client, "First", "dupe@audited2.example.com").status_code == 201
    assert _signup(client, "Second", "dupe@audited2.example.com").status_code == 409

    async def _q(db):
        return (await db.execute(select(AuditLogORM).where(AuditLogORM.action == "organization.created"))).scalars().all()
    names = [r.metadata_json["name"] for r in _db(session_factory, _q)]
    assert "First" in names and "Second" not in names


# ── Abandoned signups ────────────────────────────────────────────────────────

def test_expired_pending_signups_are_purged(session_factory):
    from app.models.pending_signup import PendingSignupORM
    from app.services.pending_signup_service import purge_expired_pending_signups

    now = utc_now()

    def _row(email: str, expires):
        return PendingSignupORM(
            email=email, name="Someone", org_name="Pending Co", password_hash="x" * 60,
            signup_token_hash=f"tok-{email}", code_hash=f"code-{email}",
            code_expires_at=now, attempts=0, expires_at=expires)

    async def _seed(db):
        db.add_all([_row("old@pending.example.com", now - timedelta(minutes=1)),
                    _row("new@pending.example.com", now + timedelta(hours=1))])

    _db(session_factory, _seed)

    async def _purge(db):
        return await purge_expired_pending_signups(db)
    assert _db(session_factory, _purge) == 1

    async def _left(db):
        return [r.email for r in (await db.execute(select(PendingSignupORM))).scalars().all()]
    left = _db(session_factory, _left)
    assert "new@pending.example.com" in left and "old@pending.example.com" not in left


def test_purge_runs_on_a_schedule():
    from app.background.celery_app import celery_app

    tasks = {entry["task"] for entry in celery_app.conf.beat_schedule.values()}
    assert "app.background.tasks.purge_pending_signups_task" in tasks


# ── Region and company name ──────────────────────────────────────────────────

def test_region_cannot_be_changed_by_the_company(client):
    body = _signup(client, "Region Co", "owner@region.example.com").json()
    before = client.get("/settings/workspace", headers=_bearer(body)).json()["region"]
    resp = client.patch("/settings/workspace", json={"region": "eu-west-1"}, headers=_bearer(body))
    assert resp.status_code == 200
    assert resp.json()["region"] == before
    assert client.get("/settings/workspace", headers=_bearer(body)).json()["region"] == before


def test_me_returns_the_company_name_and_follows_renames(client):
    body = _signup(client, "Shown Co", "owner@shown.example.com").json()
    assert client.get("/auth/me", headers=_bearer(body)).json()["organization_name"] == "Shown Co"
    client.patch("/settings/workspace", json={"name": "Shown Co Renamed"}, headers=_bearer(body))
    assert client.get("/auth/me", headers=_bearer(body)).json()["organization_name"] == "Shown Co Renamed"
