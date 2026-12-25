"""The developer portal's API docs (frontend apiReference.ts) list exactly the real /v1 routes,
with the scope each one checks. Fails when a route, method, path or scope drifts from the docs."""
import re
from pathlib import Path

import pytest

CATALOG = Path(__file__).resolve().parents[2] / "frontend/src/dashboards/developer/components/api-keys/apiReference.ts"
pytestmark = pytest.mark.skipif(not CATALOG.exists(), reason="frontend sources not present")


def documented() -> dict[tuple[str, str], str]:
    text = CATALOG.read_text()
    block = text[text.index("export const ENDPOINTS"):text.index("export const GROUPS")]
    entries = re.findall(r'method: "(\w+)",\s*path: "([^"]+)",.*?scope: "([^"]+)"', block, re.S)
    out = {(m, p): s for m, p, s in entries}
    assert len(out) == len(entries), "an endpoint is documented twice"
    return out


def implemented() -> dict[tuple[str, str], str | None]:
    from fastapi.routing import APIRoute

    from app.main import app

    def scope_of(dependant):
        for dep in dependant.dependencies:
            found = getattr(dep.call, "required_scope", None)
            if found is not None:
                return found.value
            inner = scope_of(dep)
            if inner:
                return inner
        return None

    out = {}
    for route in app.routes:
        if isinstance(route, APIRoute) and route.path.startswith("/v1/"):
            for method in route.methods - {"HEAD", "OPTIONS"}:
                out[(method, route.path)] = scope_of(route.dependant)
    return out


def test_docs_list_every_v1_route_and_nothing_else():
    docs, real = documented(), implemented()
    assert set(docs) == set(real), {"undocumented": sorted(set(real) - set(docs)), "not real": sorted(set(docs) - set(real))}


def test_docs_show_the_scope_each_route_checks():
    docs, real = documented(), implemented()
    assert all(real[k] for k in real), {k: v for k, v in real.items() if not v}        # every /v1 route needs a scope
    assert {k: docs[k] for k in docs} == {k: real[k] for k in docs}
