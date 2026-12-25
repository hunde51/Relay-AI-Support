"""The portal's global search finds a ticket by its id (2026-12-25)."""
from test_org_rbac import H, signup


def test_ticket_list_search_matches_the_ticket_id(client):
    owner = signup(client, "Find Co", "owner@find.example.com")
    h = H(owner["access_token"])
    tid = client.post("/tickets", json={"title": "Login broken", "message": "Help"}, headers=h).json()["id"]
    client.post("/tickets", json={"title": "Other", "message": "Else"}, headers=h)
    for term in (tid, tid[-6:].lower(), "login"):
        r = client.get("/tickets", params={"search": term}, headers=h)
        assert r.status_code == 200, r.text
        assert [t["id"] for t in r.json()["items"]] == [tid], term
