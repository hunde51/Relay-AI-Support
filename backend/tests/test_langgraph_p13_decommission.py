"""Phase P13: the original ("v1") AI pipeline is gone (docs/recovery/35-langgraph-p13-decommission.md)."""
import importlib.util
import re
from pathlib import Path

import pytest

BACKEND = Path(__file__).parents[1]
REMOVED = ("app.ai_engine.graph", "app.ai_engine.agents", "app.ai_engine.state", "app.ai_engine.prompts",
           "app.ai_engine.llm", "app.ai_engine.tool_integration", "app.services.agent_service")


def test_the_old_modules_are_gone_and_nothing_refers_to_them():
    assert [m for m in REMOVED if importlib.util.find_spec(m)] == []
    names = "|".join(re.escape(m) for m in REMOVED)
    short = r"from app\.ai_engine import .*\b(graph|agents|state|prompts|llm|tool_integration)\b"
    offenders = [f"{path.relative_to(BACKEND)}:{n}" for path in (BACKEND / "app").rglob("*.py")
                 for n, line in enumerate(path.read_text().splitlines(), 1)
                 if re.search(rf"({names})\b|{short}|agent_graph|AI_WORKFLOW_VERSION", line)]
    assert offenders == []


def test_an_old_switch_in_the_environment_is_ignored(monkeypatch):
    """A leftover ``AI_WORKFLOW_VERSION=v1`` in an .env must not stop the application."""
    from app.core.config import Settings

    monkeypatch.setenv("AI_WORKFLOW_VERSION", "v1")
    assert not hasattr(Settings(_env_file=None), "AI_WORKFLOW_VERSION")


@pytest.fixture()
def headers(client):
    r = client.post("/organizations", json={"org_name": "Gone Co", "admin_email": "owner@gone.example.com",
                                            "admin_name": "Owner", "password": "Password123!"})
    assert r.status_code == 201, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


@pytest.mark.parametrize("method, path, instead", [
    ("post", "/agent/process/TKT-1", "/ai/tickets/"), ("get", "/agent/logs/TKT-1", "/ai/tickets/")])
def test_the_old_agent_endpoints_explain_where_to_go(client, headers, method, path, instead):
    assert client.request(method, path).status_code == 401
    r = client.request(method, path, headers=headers)
    assert r.status_code == 410, r.text
    assert r.json()["detail"]["code"] == "endpoint_removed" and instead in r.json()["detail"]["message"]


def test_every_registered_tool_only_reads():
    from app.services.tool_service import TOOL_REGISTRY

    assert set(TOOL_REGISTRY) == {
        "get_ticket", "get_ticket_messages", "get_ticket_timeline", "get_customer_profile",
        "get_customer_ticket_history", "get_organization_settings", "search_knowledge", "draft_customer_reply"}
