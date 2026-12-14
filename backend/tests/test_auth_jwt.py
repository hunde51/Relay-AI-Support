import pytest
from importlib import util

pytestmark = pytest.mark.asyncio

HAS_PYJWT = util.find_spec("jwt") is not None


def test_issue_token_format(client, session_factory):
    """Dev token mint requires a REAL persisted user — no identity forging."""
    import asyncio

    async def _seed_user():
        from app.models.org import OrganizationORM, OrganizationSettingsORM, UserORM
        async with session_factory() as db:
            db.add(OrganizationORM(id="ORG-TOK", name="Tok Org", slug="tok-org"))
            await db.flush()
            db.add(OrganizationSettingsORM(organization_id="ORG-TOK"))
            db.add(UserORM(
                id="USR-TOK",
                organization_id="ORG-TOK",
                name="Token User",
                email="tok@relayai.test",
                role="developer",
                password_hash="x",
                is_active=True,
            ))
            await db.commit()

    asyncio.run(_seed_user())

    resp = client.post("/auth/token", json={"user_id": "USR-TOK", "organization_id": "ORG-TOK", "role": "developer"})
    assert resp.status_code == 200
    tok = resp.json()["access_token"]
    if HAS_PYJWT:
        assert tok.count(".") == 2  # JWT has 3 parts
    else:
        # base64 fallback
        assert "=" in tok or len(tok) > 10


def test_issue_token_rejects_unknown_identity(client):
    """No user in the DB -> no token. Prevents minting arbitrary identities."""
    resp = client.post("/auth/token", json={"user_id": "U1", "organization_id": "ORG1", "role": "developer"})
    assert resp.status_code == 404
