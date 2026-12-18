import pytest
from sqlalchemy import select

from app.db.models import AISuggestedActionORM, AuditLogORM, OrganizationORM, TicketORM, UserORM
from app.db.seed import DEFAULT_ORG_ID


async def create_user(db, role: str):
    u = UserORM(organization_id=DEFAULT_ORG_ID, name=f"{role} user", email=f"{role}@example.com", role=role)
    db.add(u)
    await db.flush()
    return u


@pytest.mark.asyncio
async def test_approve_requires_role(client, session_factory):
    async with session_factory() as db:
        db.add(OrganizationORM(id=DEFAULT_ORG_ID, name="Default", slug="default"))
        await db.flush()
        ticket = TicketORM(id="TID-1", organization_id=DEFAULT_ORG_ID, title="T", message="M")
        db.add(ticket)
        action = AISuggestedActionORM(
            ai_run_id="AIR-TEST",
            organization_id=DEFAULT_ORG_ID,
            ticket_id="TID-1",
            action_type="resolve_ticket",
            payload={},
            risk_level="high",
            requires_approval=True,
        )
        db.add(action)
        agent = await create_user(db, "developer")  # developers cannot approve
        admin = await create_user(db, "admin")
        await db.commit()

        agent_tok = client.post(
            "/auth/token",
            json={"user_id": agent.id, "organization_id": DEFAULT_ORG_ID, "role": "developer"},
        ).json()["access_token"]
        admin_tok = client.post(
            "/auth/token",
            json={"user_id": admin.id, "organization_id": DEFAULT_ORG_ID, "role": "admin"},
        ).json()["access_token"]

        resp = client.post(
            f"/ai/actions/{action.id}/approve",
            json={},
            headers={"Authorization": f"Bearer {agent_tok}"},
        )
        assert resp.status_code == 403

        resp2 = client.post(
            f"/ai/actions/{action.id}/approve",
            json={},
            headers={"Authorization": f"Bearer {admin_tok}"},
        )
        assert resp2.status_code == 200

        result = await db.execute(select(AuditLogORM).where(AuditLogORM.resource_id == action.id))
        logs = result.scalars().all()
        assert len(logs) >= 1
