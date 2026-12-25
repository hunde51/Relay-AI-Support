"""The portal's API console calls /v1 from the browser: CORS must allow its headers and expose the answers."""

ORIGIN = "http://localhost:3000"


def test_preflight_allows_api_key_and_idempotency_key(client):
    r = client.options("/v1/tickets", headers={
        "Origin": ORIGIN,
        "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "x-api-key,content-type,idempotency-key",
    })
    assert r.status_code == 200, r.text
    assert r.headers["access-control-allow-origin"] == ORIGIN
    allowed = r.headers["access-control-allow-headers"].lower()
    for header in ("x-api-key", "content-type", "idempotency-key"):
        assert header in allowed


def test_responses_expose_rate_limit_request_id_and_retry_headers(client):
    r = client.get("/v1/knowledge/documents", headers={"Origin": ORIGIN, "X-API-Key": "relayai_test_nope"})
    assert r.status_code == 401
    exposed = {h.strip().lower() for h in r.headers["access-control-expose-headers"].split(",")}
    assert {"x-request-id", "x-ratelimit-limit", "x-ratelimit-remaining", "retry-after",
            "idempotent-replay"} <= exposed


def test_unknown_origins_get_no_cors_grant(client):
    r = client.get("/v1/knowledge/documents", headers={"Origin": "https://evil.example",
                                                       "X-API-Key": "relayai_test_nope"})
    assert "access-control-allow-origin" not in r.headers
