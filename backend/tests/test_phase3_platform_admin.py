"""Phase 3 platform admin tests: identity, company lifecycle, plans, key revocation, audit."""
import pytest
from platform_support import platform_headers, platform_token  # noqa: E402  (doc 20)


# ── Helpers ───────────────────────────────────────────────────────────────────

def _create_company(client, name="TestCo"):
    resp = client.post(
        "/organizations",
        json={"org_name": name, "admin_email": f"{name.lower()}@example.com",
              "admin_name": "Owner", "password": "Password123!"},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def _bootstrap_admin(client):
    """Doc 20: bootstrap returns no token — this signs in and adds a step-up token."""
    return platform_headers(client)


def _admin_headers(headers: dict) -> dict:
    return headers


# ── Bootstrap and login ───────────────────────────────────────────────────────

def test_bootstrap_creates_admin(client):
    from platform_support import bootstrap

    r = bootstrap(client)
    assert r.status_code == 201 and r.json()["role"] == "superadmin"
    assert "access_token" not in r.json()  # doc 20: sign in next


def test_admin_login(client):
    _bootstrap_admin(client)
    resp = client.post(
        "/platform-admin/api/auth/login",
        json={"email": "ops@relay.ai", "password": "PlatformPass123!"},
    )
    assert resp.status_code == 200
    assert "access_token" in resp.json()
    assert resp.json()["email"] == "ops@relay.ai"


def test_admin_login_wrong_password(client):
    _bootstrap_admin(client)
    resp = client.post(
        "/platform-admin/api/auth/login",
        json={"email": "ops@relay.ai", "password": "wrong"},
    )
    assert resp.status_code == 401


def test_admin_me(client):
    token = _bootstrap_admin(client)
    resp = client.get("/platform-admin/api/auth/me", headers=_admin_headers(token))
    assert resp.status_code == 200
    assert resp.json()["email"] == "ops@relay.ai"


# ── Authorization gates ───────────────────────────────────────────────────────

def test_anonymous_blocked(client):
    assert client.get("/platform-admin/api/overview").status_code == 401
    assert client.get("/platform-admin/api/companies").status_code == 401
    assert client.get("/platform-admin/api/audit").status_code == 401


def test_customer_jwt_blocked(client):
    """A customer-company JWT must not access platform-admin routes."""
    company = _create_company(client, "CustBlock")
    cust_token = company["access_token"]
    headers = {"Authorization": f"Bearer {cust_token}"}

    assert client.get("/platform-admin/api/overview", headers=headers).status_code == 401
    assert client.get("/platform-admin/api/companies", headers=headers).status_code == 401
    assert client.post("/platform-admin/api/companies/x/suspend",
                       json={"reason": "test (doc 20)"}, headers=headers).status_code == 401


def test_api_key_blocked(client):
    """API keys must not access platform-admin routes."""
    company = _create_company(client, "APIKeyBlock")
    cust_headers = {"Authorization": f"Bearer {company['access_token']}"}
    key_resp = client.post("/api-keys", json={"name": "k", "scopes": ["tickets:read", "tickets:write"]}, headers=cust_headers)
    assert key_resp.status_code == 201
    raw_key = key_resp.json()["key"]

    assert client.get(
        "/platform-admin/api/overview",
        headers={"X-API-Key": raw_key},
    ).status_code == 401


# ── Overview ──────────────────────────────────────────────────────────────────

def test_platform_overview(client):
    _create_company(client, "OvCo1")
    _create_company(client, "OvCo2")
    token = _bootstrap_admin(client)
    resp = client.get("/platform-admin/api/overview", headers=_admin_headers(token))
    assert resp.status_code == 200
    data = resp.json()
    assert "total_companies" in data
    assert data["total_companies"] >= 2
    assert "active_companies" in data
    assert "total_api_keys" in data


# ── Company directory ─────────────────────────────────────────────────────────

def test_list_companies(client):
    _create_company(client, "ListCo1")
    _create_company(client, "ListCo2")
    token = _bootstrap_admin(client)
    resp = client.get("/platform-admin/api/companies", headers=_admin_headers(token))
    assert resp.status_code == 200
    data = resp.json()
    assert "items" in data
    assert data["total"] >= 2


def test_list_companies_search(client):
    _create_company(client, "SearchUniqueXYZ")
    token = _bootstrap_admin(client)
    resp = client.get(
        "/platform-admin/api/companies?search=SearchUniqueXYZ",
        headers=_admin_headers(token),
    )
    assert resp.status_code == 200
    items = resp.json()["items"]
    assert len(items) >= 1
    assert any("SearchUniqueXYZ" in c["name"] for c in items)


def test_get_company_detail(client):
    company = _create_company(client, "DetailCo")
    token = _bootstrap_admin(client)
    resp = client.get(
        f"/platform-admin/api/companies/{company['organization_id']}",
        headers=_admin_headers(token),
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["id"] == company["organization_id"]
    assert "api_keys" in data
    assert "usage_this_month" in data
    assert "request_summary_30d" in data


def test_get_company_detail_not_found(client):
    token = _bootstrap_admin(client)
    resp = client.get(
        "/platform-admin/api/companies/ORG-DOESNOTEXIST",
        headers=_admin_headers(token),
    )
    assert resp.status_code == 404


# ── Company lifecycle ─────────────────────────────────────────────────────────

def test_suspend_and_restore_company(client):
    company = _create_company(client, "SuspendCo")
    org_id = company["organization_id"]
    token = _bootstrap_admin(client)
    headers = _admin_headers(token)

    # Suspend
    resp = client.post(
        f"/platform-admin/api/companies/{org_id}/suspend",
        json={"reason": "Potential abuse detected"},
        headers=headers,
    )
    assert resp.status_code == 200
    assert resp.json()["status"] == "suspended"

    # Company portal should now be blocked
    cust_headers = {"Authorization": f"Bearer {company['access_token']}"}
    blocked = client.get("/dashboard/summary", headers=cust_headers)
    assert blocked.status_code == 403

    # Restore
    resp2 = client.post(
        f"/platform-admin/api/companies/{org_id}/restore",
        json={"reason": "Issue resolved"},
        headers=headers,
    )
    assert resp2.status_code == 200
    assert resp2.json()["status"] == "active"

    # Company portal accessible again
    unblocked = client.get("/dashboard/summary", headers=cust_headers)
    assert unblocked.status_code == 200


def test_suspend_already_suspended(client):
    company = _create_company(client, "DoubleSuspend")
    org_id = company["organization_id"]
    token = _bootstrap_admin(client)
    headers = _admin_headers(token)

    client.post(f"/platform-admin/api/companies/{org_id}/suspend",
                json={"reason": "first (doc 20)"}, headers=headers)
    resp = client.post(f"/platform-admin/api/companies/{org_id}/suspend",
                       json={"reason": "again (doc 20)"}, headers=headers)
    assert resp.status_code == 409 and resp.json()["detail"]["code"] == "invalid_status_transition"


def test_suspend_requires_reason(client):
    company = _create_company(client, "NoReasonCo")
    token = _bootstrap_admin(client)
    resp = client.post(
        f"/platform-admin/api/companies/{company['organization_id']}/suspend",
        json={"reason": "hi"},  # too short
        headers=_admin_headers(token),
    )
    assert resp.status_code == 422


def test_suspended_api_key_requests_blocked(client):
    """API key requests from a suspended company must be rejected."""
    company = _create_company(client, "SuspApiCo")
    cust_headers = {"Authorization": f"Bearer {company['access_token']}"}
    key_resp = client.post(
        "/api-keys",
        json={"name": "susp-key", "scopes": ["tickets:write"]},
        headers=cust_headers,
    )
    raw_key = key_resp.json()["key"]

    token = _bootstrap_admin(client)
    client.post(
        f"/platform-admin/api/companies/{company['organization_id']}/suspend",
        json={"reason": "Testing suspension enforcement"},
        headers=_admin_headers(token),
    )

    resp = client.post(
        "/v1/tickets",
        json={"title": "test", "message": "test"},
        headers={"X-API-Key": raw_key},
    )
    assert resp.status_code == 403


# ── Plan management ───────────────────────────────────────────────────────────

def test_list_plans(client):
    token = _bootstrap_admin(client)
    resp = client.get("/platform-admin/api/plans", headers=_admin_headers(token))
    assert resp.status_code == 200
    plans = resp.json()
    assert any(p["id"] == "starter" for p in plans)
    assert any(p["id"] == "enterprise" for p in plans)


def test_assign_plan(client):
    company = _create_company(client, "PlanCo")
    token = _bootstrap_admin(client)
    resp = client.post(
        f"/platform-admin/api/companies/{company['organization_id']}/plan",
        json={"plan": "pro", "reason": "Customer upgraded to pro tier"},
        headers=_admin_headers(token),
    )
    assert resp.status_code == 200
    assert resp.json()["plan"] == "pro"
    assert resp.json()["previous_plan"] == "starter"
    # Doc 18: growth/business are legacy plans of the old catalog — listed, not assignable.
    legacy = client.post(
        f"/platform-admin/api/companies/{company['organization_id']}/plan",
        json={"plan": "growth", "reason": "Customer upgraded to growth tier"},
        headers=_admin_headers(token),
    )
    assert legacy.status_code == 422 and legacy.json()["detail"]["code"] == "plan_not_assignable"


def test_assign_invalid_plan(client):
    company = _create_company(client, "BadPlanCo")
    token = _bootstrap_admin(client)
    resp = client.post(
        f"/platform-admin/api/companies/{company['organization_id']}/plan",
        json={"plan": "diamond", "reason": "Invalid plan test case here"},
        headers=_admin_headers(token),
    )
    assert resp.status_code == 422


# ── Key revocation ────────────────────────────────────────────────────────────

def test_admin_revoke_api_key(client):
    company = _create_company(client, "RevokeKeyCo")
    cust_headers = {"Authorization": f"Bearer {company['access_token']}"}
    key_resp = client.post("/api-keys", json={"name": "k-to-revoke", "scopes": ["tickets:read", "tickets:write"]}, headers=cust_headers)
    key_id = key_resp.json()["id"]
    raw_key = key_resp.json()["key"]

    token = _bootstrap_admin(client)
    resp = client.post(
        f"/platform-admin/api/companies/{company['organization_id']}/api-keys/{key_id}/revoke",
        json={"reason": "Key potentially compromised — emergency revocation"},
        headers=_admin_headers(token),
    )
    assert resp.status_code == 200
    assert resp.json()["revoked"] is True

    # Revoked key should now fail
    blocked = client.post(
        "/v1/tickets",
        json={"title": "t", "message": "m"},
        headers={"X-API-Key": raw_key},
    )
    assert blocked.status_code == 401


def test_admin_revoke_key_not_found(client):
    company = _create_company(client, "NoKeyCo")
    token = _bootstrap_admin(client)
    resp = client.post(
        f"/platform-admin/api/companies/{company['organization_id']}/api-keys/AK-NOTEXIST/revoke",
        json={"reason": "Key does not exist test"},
        headers=_admin_headers(token),
    )
    assert resp.status_code == 404


# ── Audit trail ───────────────────────────────────────────────────────────────

def test_audit_records_lifecycle_actions(client):
    company = _create_company(client, "AuditCo")
    org_id = company["organization_id"]
    token = _bootstrap_admin(client)
    headers = _admin_headers(token)

    client.post(f"/platform-admin/api/companies/{org_id}/suspend",
                json={"reason": "Audit test suspension action"}, headers=headers)
    client.post(f"/platform-admin/api/companies/{org_id}/restore",
                json={"reason": "Audit test restore action"}, headers=headers)

    resp = client.get(
        f"/platform-admin/api/audit?company_id={org_id}",
        headers=headers,
    )
    assert resp.status_code == 200
    items = resp.json()["items"]
    actions = [e["action"] for e in items]
    assert "company.suspend" in actions
    assert "company.restore" in actions


def test_audit_records_plan_change(client):
    company = _create_company(client, "PlanAuditCo")
    org_id = company["organization_id"]
    token = _bootstrap_admin(client)
    headers = _admin_headers(token)

    client.post(
        f"/platform-admin/api/companies/{org_id}/plan",
        json={"plan": "enterprise", "reason": "Upgrade verified by sales team"},
        headers=headers,
    )
    resp = client.get(f"/platform-admin/api/audit?company_id={org_id}", headers=headers)
    assert resp.status_code == 200
    actions = [e["action"] for e in resp.json()["items"]]
    assert "company.plan_change" in actions


def test_audit_no_secrets_in_records(client):
    """Audit entries must not contain API key material."""
    company = _create_company(client, "SecretAuditCo")
    cust_headers = {"Authorization": f"Bearer {company['access_token']}"}
    key_resp = client.post("/api-keys", json={"name": "secret-k", "scopes": ["tickets:read", "tickets:write"]}, headers=cust_headers)
    key_id = key_resp.json()["id"]

    token = _bootstrap_admin(client)
    headers = _admin_headers(token)
    client.post(
        f"/platform-admin/api/companies/{company['organization_id']}/api-keys/{key_id}/revoke",
        json={"reason": "Checking audit does not expose secrets here"},
        headers=headers,
    )

    resp = client.get("/platform-admin/api/audit", headers=headers)
    for entry in resp.json()["items"]:
        raw = str(entry)
        assert "key_hash" not in raw
        # No full key values (they'd be 32+ chars with rlyai_ prefix)
        assert "rlyai_" not in raw.lower()
