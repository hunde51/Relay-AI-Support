"""Every API route refuses callers without the right credentials.

Walks all registered routes, so a new endpoint that forgets its auth
dependency fails here instead of shipping open. Public routes must be listed
explicitly in PUBLIC_ROUTES.
"""
from __future__ import annotations

import re

import pytest
from fastapi.routing import APIRoute

from app.main import app
from platform_support import platform_headers  # noqa: E402  (doc 20)

# (method, path) reachable without a session, each for a reason.
PUBLIC_ROUTES = {
    ("GET", "/"),
    ("GET", "/health"),
    ("GET", "/health/ready"),
    ("GET", "/metrics"),
    ("GET", "/widget.js"),
    # Sign-in, signup with email code, password recovery, session refresh
    ("POST", "/auth/login"),
    ("POST", "/auth/refresh"),
    ("POST", "/auth/token"),  # development/test only: 404 in production
    ("POST", "/auth/forgot-password"),
    ("GET", "/auth/reset-password/validate"),
    ("POST", "/auth/reset-password"),
    ("POST", "/organizations"),
    ("POST", "/auth/signup/verify"),
    ("POST", "/auth/signup/resend"),
    # Invitation links (the token is the credential)
    ("GET", "/invitations/validate/{token}"),
    ("POST", "/invitations/validate"),
    ("POST", "/invitations/accept"),
    # Platform admin sign-in, MFA challenge, one-time bootstrap, admin invitation
    ("POST", "/platform-admin/api/auth/login"),
    ("POST", "/platform-admin/api/auth/mfa/verify"),
    ("POST", "/platform-admin/api/auth/mfa/confirm"),
    ("POST", "/platform-admin/api/bootstrap"),
    ("POST", "/platform-admin/api/admins/accept"),
    # Authenticated by the Stripe signature, not a session
    ("POST", "/stripe/webhook"),
}

REFUSED = (401, 403)


def _routes():
    for route in app.routes:
        if not isinstance(route, APIRoute):
            continue
        for method in sorted(route.methods - {"HEAD", "OPTIONS"}):
            yield method, route.path


def _call(client, method: str, path: str, headers: dict | None = None):
    concrete = re.sub(r"\{[^}]+\}", "x", path)
    return client.request(method, concrete, json={}, headers=headers or {})


def test_public_route_list_matches_the_app():
    """A public route that no longer exists is stale and must be removed from the list."""
    assert PUBLIC_ROUTES <= set(_routes())


def test_every_non_public_route_refuses_anonymous_callers(client):
    open_routes = [
        (m, p, r.status_code)
        for m, p in _routes()
        if (m, p) not in PUBLIC_ROUTES and (r := _call(client, m, p)).status_code not in REFUSED
    ]
    assert open_routes == []


def test_garbage_bearer_token_is_refused(client):
    bad = {"Authorization": "Bearer not-a-real-token"}
    open_routes = [
        (m, p, r.status_code)
        for m, p in _routes()
        if (m, p) not in PUBLIC_ROUTES and (r := _call(client, m, p, bad)).status_code not in REFUSED
    ]
    assert open_routes == []


@pytest.fixture
def portal_headers(client):
    r = client.post("/organizations", json={
        "org_name": "Sweep Co", "admin_email": "owner@sweep.io",
        "admin_name": "Owner", "password": "Password123!",
    })
    assert r.status_code == 201, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def test_customer_session_cannot_open_platform_admin_routes(client, portal_headers):
    leaked = [
        (m, p, r.status_code)
        for m, p in _routes()
        if p.startswith("/platform-admin/") and (m, p) not in PUBLIC_ROUTES
        and (r := _call(client, m, p, portal_headers)).status_code not in REFUSED
    ]
    assert leaked == []


def test_platform_admin_session_cannot_open_customer_portal_routes(client):
    admin = platform_headers(client)
    portal_paths = ("/tickets", "/api-keys", "/members", "/organizations/current",
                    "/knowledge/documents", "/usage/summary", "/settings/workspace", "/auth/me")
    leaked = [(p, r.status_code) for p in portal_paths
              if (r := client.get(p, headers=admin)).status_code not in REFUSED]
    assert leaked == []
