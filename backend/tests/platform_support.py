"""Platform-admin helpers for tests (doc 20).

``platform_headers(client)`` returns headers of a signed-in superadmin with a fresh step-up
token: bootstrap (first admin) or login, then ``POST /auth/reauth``. Other roles are created
directly through the service (``create_platform_admin``) and signed in the same way.
"""
from __future__ import annotations

import asyncio

BOOTSTRAP_SECRET = "test-bootstrap-secret-0123456789abcdef"
SUPER_EMAIL = "ops@relay.ai"
PASSWORD = "PlatformPass123!"


def bootstrap(client, email: str = SUPER_EMAIL, password: str = PASSWORD, name: str = "Op One"):
    return client.post("/platform-admin/api/bootstrap", json={
        "email": email, "name": name, "password": password, "bootstrap_secret": BOOTSTRAP_SECRET,
    })


def login(client, email: str, password: str = PASSWORD) -> dict:
    r = client.post("/platform-admin/api/auth/login", json={"email": email, "password": password})
    assert r.status_code == 200, r.text
    return r.json()


def session_headers(client, email: str = SUPER_EMAIL, password: str = PASSWORD) -> dict:
    return {"Authorization": f"Bearer {login(client, email, password)['access_token']}"}


def reauth_headers(client, headers: dict, password: str = PASSWORD, code: str | None = None) -> dict:
    r = client.post("/platform-admin/api/auth/reauth", json={"password": password, "code": code}, headers=headers)
    assert r.status_code == 200, r.text
    return {**headers, "X-Platform-Reauth": r.json()["reauth_token"]}


def platform_headers(client, *, elevated: bool = True) -> dict:
    """Signed-in superadmin (bootstrapped on first use) with a step-up token."""
    r = bootstrap(client)
    assert r.status_code in (201, 409), r.text
    headers = session_headers(client)
    return reauth_headers(client, headers) if elevated else headers


def platform_token(client) -> str:
    """Compat for older tests: the session token only (no step-up)."""
    return platform_headers(client, elevated=False)["Authorization"].split(" ", 1)[1]


def create_platform_admin(session_factory, email: str, role: str, password: str = PASSWORD,
                          name: str = "Admin") -> str:
    from app.services import platform_admin_service as svc

    async def _go():
        async with session_factory() as db:
            admin = await svc.create_admin(db, email, name, password, role=role)
            return admin.id

    return asyncio.run(_go())


def role_headers(client, session_factory, role: str, email: str | None = None, *, elevated: bool = True) -> dict:
    email = email or f"{role}@relay.ai"
    create_platform_admin(session_factory, email, role)
    headers = session_headers(client, email)
    return reauth_headers(client, headers) if elevated else headers
