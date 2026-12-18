"""WebSocket connection manager — org-scoped broadcasts.

Every ticket event, AI stream, and notification is scoped to a single
organization. A user from Org A cannot receive Org B's events.

Design
------
- Ticket clients register with their org_id.
- AI stream clients register with (org_id, ticket_id).
- Notification clients register with (org_id, user_id).
- Widget clients authenticate via a signed session token that embeds
  the ticket_id and org_id; they register with (org_id, ticket_id).

No broadcast method accepts an unscoped payload — every caller must
supply the org_id so the manager can restrict delivery.
"""
from __future__ import annotations

import json
import logging
from collections import defaultdict

from fastapi import WebSocket

logger = logging.getLogger("app.ws")


class ConnectionManager:
    def __init__(self) -> None:
        # org_id -> list[WebSocket]
        self._ticket_clients: dict[str, list[WebSocket]] = defaultdict(list)
        # (org_id, ticket_id) -> list[WebSocket]
        self._ai_clients: dict[tuple[str, str], list[WebSocket]] = defaultdict(list)
        # (org_id, user_id) -> list[WebSocket]
        self._notification_clients: dict[tuple[str, str], list[WebSocket]] = defaultdict(list)
        # (org_id, ticket_id) -> list[WebSocket]
        self._widget_clients: dict[tuple[str, str], list[WebSocket]] = defaultdict(list)

    # ── Connect / disconnect ─────────────────────────────────────────────────

    async def connect_tickets(self, ws: WebSocket, org_id: str) -> None:
        await ws.accept()
        self._ticket_clients[org_id].append(ws)

    def disconnect_tickets(self, ws: WebSocket, org_id: str) -> None:
        clients = self._ticket_clients.get(org_id, [])
        if ws in clients:
            clients.remove(ws)

    async def connect_ai(self, ws: WebSocket, org_id: str, ticket_id: str) -> None:
        await ws.accept()
        self._ai_clients[(org_id, ticket_id)].append(ws)

    def disconnect_ai(self, ws: WebSocket, org_id: str, ticket_id: str) -> None:
        clients = self._ai_clients.get((org_id, ticket_id), [])
        if ws in clients:
            clients.remove(ws)

    async def connect_notifications(self, ws: WebSocket, org_id: str, user_id: str) -> None:
        await ws.accept()
        self._notification_clients[(org_id, user_id)].append(ws)

    def disconnect_notifications(self, ws: WebSocket, org_id: str, user_id: str) -> None:
        clients = self._notification_clients.get((org_id, user_id), [])
        if ws in clients:
            clients.remove(ws)

    async def connect_widget(self, ws: WebSocket, org_id: str, ticket_id: str) -> None:
        await ws.accept()
        self._widget_clients[(org_id, ticket_id)].append(ws)

    def disconnect_widget(self, ws: WebSocket, org_id: str, ticket_id: str) -> None:
        clients = self._widget_clients.get((org_id, ticket_id), [])
        if ws in clients:
            clients.remove(ws)

    # ── Broadcast (org-scoped) ───────────────────────────────────────────────

    async def broadcast_ticket(self, org_id: str, data: dict) -> None:
        """Send a ticket event to all portal clients in this org only."""
        payload = json.dumps(data)
        for ws in list(self._ticket_clients.get(org_id, [])):
            await _safe_send(ws, payload)

    async def broadcast_notification(self, org_id: str, user_id: str, data: dict) -> None:
        """Send a notification to a specific user in this org."""
        payload = json.dumps(data)
        for ws in list(self._notification_clients.get((org_id, user_id), [])):
            await _safe_send(ws, payload)

    async def stream_ai_step(self, org_id: str, ticket_id: str, step: dict) -> None:
        """Stream an AI step event to the portal's AI clients for this ticket.

        Never to widget clients: steps carry internal reasoning, risk, escalation notes and
        unapproved drafts. End customers only receive customer-visible messages, through
        ``stream_widget_event`` (doc langgraph-all F-02, D11).
        """
        payload = json.dumps(step)
        for ws in list(self._ai_clients.get((org_id, ticket_id), [])):
            await _safe_send(ws, payload)

    async def stream_tool_call(self, org_id: str, ticket_id: str, call: dict) -> None:
        payload = json.dumps({"tool_call": call})
        for ws in list(self._ai_clients.get((org_id, ticket_id), [])):
            await _safe_send(ws, payload)

    async def stream_widget_event(self, org_id: str, ticket_id: str, event: dict) -> None:
        payload = json.dumps(event)
        for ws in list(self._widget_clients.get((org_id, ticket_id), [])):
            await _safe_send(ws, payload)


async def _safe_send(ws: WebSocket, payload: str) -> None:
    try:
        await ws.send_text(payload)
    except Exception as exc:
        logger.debug("ws send failed: %s", exc)


manager = ConnectionManager()
