"""WebSocket endpoints — all require verified identity before accepting."""
from __future__ import annotations

import logging

import jwt
from fastapi import APIRouter, Query, WebSocket, WebSocketDisconnect

from app.core.config import settings
from app.core.ws_manager import manager
from app.services.widget_session import verify_session

logger = logging.getLogger("app.ws")

router = APIRouter(tags=["websockets"])


def _decode_portal_token(token: str) -> dict | None:
    """Decode a portal JWT and return the payload, or None on failure."""
    try:
        return jwt.decode(token, settings.JWT_SECRET, algorithms=["HS256"])
    except Exception:
        return None


# ── Portal WebSockets (require Bearer JWT as query param) ─────────────────────

@router.websocket("/ws/tickets")
async def ws_tickets(
    ws: WebSocket,
    token: str = Query(..., description="Portal JWT"),
):
    payload = _decode_portal_token(token)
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
):
    payload = _decode_portal_token(token)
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
):
    payload = _decode_portal_token(token)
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
):
    payload = _decode_portal_token(token)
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
):
    session_data = verify_session(session, expected_ticket_id=ticket_id)
    if not session_data:
        await ws.close(code=4001, reason="Invalid or expired session token")
        return

    org_id: str = session_data.get("organization_id", "")
    if not org_id:
        await ws.close(code=4001, reason="Session missing organization context")
        return

    await manager.connect_widget(ws, org_id, ticket_id)
    try:
        while True:
            await ws.receive_text()
    except WebSocketDisconnect:
        manager.disconnect_widget(ws, org_id, ticket_id)
