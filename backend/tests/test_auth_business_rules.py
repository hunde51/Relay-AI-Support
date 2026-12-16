"""Stage B — login business rules and signup conflict handling."""
import asyncio
import contextlib

from sqlalchemy import event, func, select, update
from sqlalchemy.orm import Session

from app.core.identity import PASSWORD_MAX_BYTES

STRONG = "CorrectHorse-42!"
ENVELOPE_KEYS = {"code", "message", "field_errors", "request_id"}


def _signup(client, org_name: str, email: str, password: str = STRONG):
    return client.post(
        "/organizations",
        json={"org_name": org_name, "admin_email": email, "admin_name": "Owner", "password": password},
    )


def _login(client, email: str, password: str = STRONG):
    return client.post("/auth/login", json={"email": email, "password": password})


def _run(session_factory, fn):
    async def _go():
        async with session_factory() as db:
            result = await fn(db)
            await db.commit()
            return result
    return asyncio.run(_go())


def _set_org_status(session_factory, org_id: str, status: str):
    from app.models.org import OrganizationORM
    _run(session_factory, lambda db: db.execute(
        update(OrganizationORM).where(OrganizationORM.id == org_id).values(status=status)))


def _count(session_factory, model, *where):
    async def _q(db):
        return (await db.execute(select(func.count()).select_from(model).where(*where))).scalar_one()
    return _run(session_factory, _q)


@contextlib.contextmanager
def _inject_once_before_flush(factory):
    """Add a competing row inside the request's own transaction, once.

    This reproduces the window between signup's pre-checks and its INSERTs:
    the pre-checks have already passed, then a conflicting row appears, and
    only the database unique index can catch it.
    """
    fired = {"done": False}

    def _listener(session, flush_context, instances):
        if not fired["done"]:
            fired["done"] = True
            session.add(factory())

    event.listen(Session, "before_flush", _listener)
    try:
        yield fired
    finally:
        event.remove(Session, "before_flush", _listener)


# ── Login: suspended organizations ───────────────────────────────────────────

def test_login_rejected_for_suspended_org_after_valid_credentials(client, session_factory):
    """Doc 20: a closed company rejects everyone; while suspended only the owner signs in, and
    only to a restricted view (status + export)."""
    org_id = _signup(client, "Suspend Me", "owner@suspend.example.com").json()["organization_id"]
    _set_org_status(session_factory, org_id, "closed")

    resp = _login(client, "owner@suspend.example.com")
    assert resp.status_code == 403
    body = resp.json()
    assert "access_token" not in body and "refresh_token" not in body
    assert {"code", "message", "request_id"} <= set(body["detail"])
    assert body["detail"]["code"] == "organization_suspended"

    _set_org_status(session_factory, org_id, "suspended")
    resp = _login(client, "owner@suspend.example.com")
    assert resp.status_code == 200
    headers = {"Authorization": f"Bearer {resp.json()['access_token']}"}
    assert client.get("/organizations/current", headers=headers).json()["restricted"] is True
    assert client.get("/settings/workspace", headers=headers).status_code == 403


def test_suspended_org_with_wrong_password_gets_generic_401(client, session_factory):
    """Suspension must not be disclosed to someone who doesn't know the password."""
    org_id = _signup(client, "Quiet Suspend", "owner@quiet.example.com").json()["organization_id"]
    _set_org_status(session_factory, org_id, "suspended")

    resp = _login(client, "owner@quiet.example.com", "Wrong-password-1")
    assert resp.status_code == 401
    assert resp.json()["detail"]["code"] == "invalid_credentials"


def test_login_works_again_after_reactivation(client, session_factory):
    org_id = _signup(client, "Come Back", "owner@back.example.com").json()["organization_id"]
    _set_org_status(session_factory, org_id, "closed")
    assert _login(client, "owner@back.example.com").status_code == 403
    _set_org_status(session_factory, org_id, "active")
    resp = _login(client, "owner@back.example.com")
    assert resp.status_code == 200
    assert resp.json()["access_token"]
    headers = {"Authorization": f"Bearer {resp.json()['access_token']}"}
    assert client.get("/organizations/current", headers=headers).json()["restricted"] is False


def test_existing_token_rejected_once_org_suspended(client, session_factory):
    """Pre-existing check in require_portal_user must remain intact."""
    signup = _signup(client, "Token Holder", "owner@holder.example.com").json()
    headers = {"Authorization": f"Bearer {signup['access_token']}"}
    assert client.get("/settings/workspace", headers=headers).status_code == 200
    _set_org_status(session_factory, signup["organization_id"], "suspended")
    assert client.get("/settings/workspace", headers=headers).status_code == 403


# ── Login: generic failures ──────────────────────────────────────────────────

def test_unknown_email_and_wrong_password_are_indistinguishable(client):
    _signup(client, "Generic Errors", "owner@generic.example.com")
    wrong_pw = _login(client, "owner@generic.example.com", "Not-the-password-1")
    unknown = _login(client, "nobody@generic.example.com")
    assert wrong_pw.status_code == unknown.status_code == 401
    assert wrong_pw.json()["detail"]["code"] == unknown.json()["detail"]["code"] == "invalid_credentials"
    assert wrong_pw.json()["detail"]["message"] == unknown.json()["detail"]["message"]


def test_inactive_user_cannot_login(client, session_factory):
    from app.models.org import UserORM
    _signup(client, "Inactive", "owner@inactive.example.com")
    _run(session_factory, lambda db: db.execute(
        update(UserORM).where(UserORM.email == "owner@inactive.example.com").values(is_active=False)))
    resp = _login(client, "owner@inactive.example.com")
    assert resp.status_code == 401
    assert resp.json()["detail"]["code"] == "invalid_credentials"


def test_login_rejects_password_longer_than_bcrypt_limit_without_truncation(client):
    """A >72-byte password whose first 72 bytes match must NOT authenticate."""
    password = "p" * PASSWORD_MAX_BYTES  # valid: exactly 72 bytes
    assert _signup(client, "Long Pw", "owner@longpw.example.com", password).status_code == 201
    assert _login(client, "owner@longpw.example.com", password).status_code == 200
    resp = _login(client, "owner@longpw.example.com", password + "EXTRA")
    assert resp.status_code == 401
    assert resp.json()["detail"]["code"] == "invalid_credentials"


# ── Signup conflicts ─────────────────────────────────────────────────────────

def test_signup_existing_email_returns_409_envelope(client):
    assert _signup(client, "First Co", "dup@conflict.example.com").status_code == 201
    resp = _signup(client, "Second Co", "dup@conflict.example.com")
    assert resp.status_code == 409
    detail = resp.json()["detail"]
    assert set(detail) == ENVELOPE_KEYS
    assert detail["code"] == "email_already_registered"
    assert "admin_email" in detail["field_errors"]


def test_signup_same_org_name_gets_next_free_slug(client, session_factory):
    """Names may repeat; slugs never do (company, company-2, ...). Step 5 rule,
    superseding the Step 4 behaviour that returned 409 organization_exists."""
    from app.models.org import OrganizationORM
    assert _signup(client, "Same Name", "one@slug.example.com").status_code == 201
    second = _signup(client, "Same Name", "two@slug.example.com")
    assert second.status_code == 201

    async def _slugs(db):
        rows = await db.execute(select(OrganizationORM.slug).where(OrganizationORM.name == "Same Name"))
        return sorted(r[0] for r in rows)
    assert _run(session_factory, _slugs) == ["same-name", "same-name-2"]


def test_signup_email_race_maps_integrity_error_to_409_and_rolls_back(client, session_factory):
    from app.models.org import (
        NotificationSettingsORM,
        OrganizationORM,
        OrganizationSettingsORM,
        UserORM,
    )
    first_org = _signup(client, "Race Winner", "winner@race.example.com").json()["organization_id"]

    def _competitor():
        return UserORM(organization_id=first_org, name="Racer", email="contested@race.example.com",
                       role="developer")

    with _inject_once_before_flush(_competitor) as fired:
        resp = _signup(client, "Race Loser", "contested@race.example.com")
    assert fired["done"], "race window was not exercised"

    assert resp.status_code == 409
    body = resp.text.lower()
    assert resp.json()["detail"]["code"] == "email_already_registered"
    for leak in ("unique", "constraint", "insert", "sqlite", "integrity"):
        assert leak not in body
    # Atomicity: org, user and both settings rows of the losing signup are gone.
    assert _count(session_factory, OrganizationORM, OrganizationORM.name == "Race Loser") == 0
    assert _count(session_factory, UserORM, UserORM.email == "contested@race.example.com") == 0
    assert _count(session_factory, OrganizationSettingsORM) == 1
    assert _count(session_factory, NotificationSettingsORM) == 1


def test_signup_slug_race_retries_with_fresh_transaction(client, session_factory):
    """A slug taken between the availability check and the INSERT is caught by
    the unique index; signup rolls back and retries instead of failing."""
    from app.models.org import OrganizationORM, UserORM

    with _inject_once_before_flush(lambda: OrganizationORM(name="Squatter", slug="slug-race")) as fired:
        resp = _signup(client, "Slug Race", "owner@slugrace.example.com")
    assert fired["done"]
    assert resp.status_code == 201, resp.text
    # The failed attempt left nothing behind; exactly one org and one user exist.
    assert _count(session_factory, OrganizationORM) == 1
    assert _count(session_factory, UserORM, UserORM.email == "owner@slugrace.example.com") == 1


def test_signup_after_conflict_still_works(client):
    """The session/transaction must be usable after a rolled-back conflict."""
    _signup(client, "Alpha", "alpha@after.example.com")
    assert _signup(client, "Beta", "alpha@after.example.com").status_code == 409
    resp = _signup(client, "Beta", "beta@after.example.com")
    assert resp.status_code == 201
    assert _login(client, "beta@after.example.com").status_code == 200
