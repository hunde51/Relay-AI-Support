"""Centralized RBAC role taxonomy and route-permission constants.

Single source of truth for company-portal roles. All routers must import
their role sets from here — no per-file role lists.

Portal roles (persisted on UserORM.role):
  admin      — full company control (settings, billing limits, team)
  manager    — operational control (tickets, AI approval, knowledge)
  developer  — technical surfaces (API keys, knowledge, integrations)
  agent      — ticket handling only (support agent)
  viewer     — read-only (future)
"""
from __future__ import annotations

# Canonical role registry
PORTAL_ROLES = ("admin", "manager", "developer", "agent", "viewer")

# Capability role sets
ROLE_SETTINGS_WRITE = ("admin", "manager")
ROLE_BILLING_OVERRIDE = ("admin",)
ROLE_TEAM_MANAGE = ("admin", "manager")
ROLE_INVITE = ("admin", "manager")
ROLE_TICKET_WRITE = ("admin", "developer", "manager", "agent")
ROLE_KB_WRITE = ("admin", "developer", "manager")
ROLE_KEY_WRITE = ("admin", "developer")
ROLE_AI_WRITE = ("admin", "developer", "manager", "agent")
ROLE_AI_APPROVAL = ("admin", "manager")
ROLE_EMAIL_INTEGRATION = ("admin", "developer", "manager")
ROLE_WEBHOOK_MANAGE = ("admin",)
ROLE_WIDGET_KEY = ("admin", "developer", "manager")
ROLE_WIDGET_REVOKE = ("admin",)

# Allowed roles that can be assigned via invitations (admin/manager only may invite)
INVITABLE_ROLES = ("admin", "developer", "viewer", "manager", "agent")
