"""WebSocket endpoints — all require verified identity before accepting."""
from __future__ import annotations

import logging

import jwt
from fastapi import APIRouter, Depends, Query, WebSocket, WebSocketDisconnect
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.ws_manager import manager
from app.db.database import get_db
from app.models.org import OrganizationORM, UserORM
from app.services.widget_session import verify_session

logger = logging.getLogger("app.ws")

router = APIRouter(tags=["websockets"])


def _decode_portal_token(token: str) -> dict | None:
    """Decode a portal JWT and return the payload, or None on failure.

    Only short-lived access tokens are accepted (same rule as AuthMiddleware):
    refresh tokens and other HS256 tokens must not open a socket.
    """
    try:
        payload = jwt.decode(token, settings.JWT_SECRET, algorithms=["HS256"])
    except Exception:
        return None
    if payload.get("typ") != "access":
        return None
    return payload


async def _authenticate_portal_ws(token: str, db: AsyncSession) -> dict | None:
    """Apply the same membership checks as ``require_portal_user`` to a socket.

    The user must still be an active (not removed) member of the token's
    organization, the token's security version must match (logout, password
    reset, deactivation and removal revoke it), and the organization must not
    be suspended. The DB connection is released before the socket is accepted.
    """
    payload = _decode_portal_token(token)
    try:
        if not payload or not payload.get("org") or not payload.get("sub"):
            return None
        user = (await db.execute(
            select(UserORM).where(
                UserORM.id == payload["sub"],
                UserORM.organization_id == payload["org"],
                UserORM.is_active == True,  # noqa: E712
                UserORM.removed_at.is_(None),
            )
        )).scalar_one_or_none()
        ver = payload.get("ver")
        if not user or not isinstance(ver, int) or ver != int(user.token_version or 0):
            return None
        org = await db.get(OrganizationORM, payload["org"])
        if not org or getattr(org, "status", "active") != "active":
            return None
        return payload
    finally:
        await db.close()


# ── Portal WebSockets (require Bearer JWT as query param) ─────────────────────

@router.websocket("/ws/tickets")
async def ws_tickets(
    ws: WebSocket,
    token: str = Query(..., description="Portal JWT"),
    db: AsyncSession = Depends(get_db),
):
    payload = await _authenticate_portal_ws(token, db)
    if not payload or not payload.get("org"):
        await ws.close(code=4001, reason="Unauthorized")
        return

    org_id: str = payload["org"]
    await manager.connect_tickets(ws, org_id)
    try:
        while True:
            await ws.receive_text()
    except WebSocketDisconnect:
        manager.disconnect_tickets(ws, org_id)


@router.websocket("/ws/ai-stream/{ticket_id}")
async def ws_ai_stream(
    ws: WebSocket,
    ticket_id: str,
    token: str = Query(..., description="Portal JWT"),
    db: AsyncSession = Depends(get_db),
):
    payload = await _authenticate_portal_ws(token, db)
    if not payload or not payload.get("org"):
        await ws.close(code=4001, reason="Unauthorized")
        return

    org_id: str = payload["org"]
    await manager.connect_ai(ws, org_id, ticket_id)
    try:
        while True:
            await ws.receive_text()
    except WebSocketDisconnect:
        manager.disconnect_ai(ws, org_id, ticket_id)


@router.websocket("/ws/ai-runs/{ticket_id}")
async def ws_ai_runs(
    ws: WebSocket,
    ticket_id: str,
    token: str = Query(..., description="Portal JWT"),
    db: AsyncSession = Depends(get_db),
):
    payload = await _authenticate_portal_ws(token, db)
    if not payload or not payload.get("org"):
        await ws.close(code=4001, reason="Unauthorized")
        return

    org_id: str = payload["org"]
    await manager.connect_ai(ws, org_id, ticket_id)
    try:
        while True:
            await ws.receive_text()
    except WebSocketDisconnect:
        manager.disconnect_ai(ws, org_id, ticket_id)


@router.websocket("/ws/notifications")
async def ws_notifications(
    ws: WebSocket,
    token: str = Query(..., description="Portal JWT"),
    db: AsyncSession = Depends(get_db),
):
    payload = await _authenticate_portal_ws(token, db)
    if not payload or not payload.get("org") or not payload.get("sub"):
        await ws.close(code=4001, reason="Unauthorized")
        return

    org_id: str = payload["org"]
    user_id: str = payload["sub"]
    await manager.connect_notifications(ws, org_id, user_id)
    try:
        while True:
            await ws.receive_text()
    except WebSocketDisconnect:
        manager.disconnect_notifications(ws, org_id, user_id)


# ── Widget WebSocket (authenticated via signed session token) ─────────────────

@router.websocket("/ws/widget/{ticket_id}")
async def ws_widget(
    ws: WebSocket,
    ticket_id: str,
    session: str = Query(..., description="Signed widget session token"),
    db: AsyncSession = Depends(get_db),
):
    session_data = verify_session(session, expected_ticket_id=ticket_id)
    if not session_data:
        await ws.close(code=4001, reason="Invalid or expired session token")
        return

    org_id: str = session_data.get("organization_id", "")
    if not org_id:
        await ws.close(code=4001, reason="Session missing organization context")
        return

    # A suspended organization's widget is blocked on HTTP (external API);
    # the socket follows the same rule.
    try:
        org = await db.get(OrganizationORM, org_id)
        org_active = bool(org) and getattr(org, "status", "active") == "active"
    finally:
        await db.close()
    if not org_active:
        await ws.close(code=4003, reason="Organization unavailable")
        return

    await manager.connect_widget(ws, org_id, ticket_id)
    try:
        while True:
            await ws.receive_text()
    except WebSocketDisconnect:
        manager.disconnect_widget(ws, org_id, ticket_id)
