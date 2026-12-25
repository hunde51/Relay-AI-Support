// Unit tests for the API docs code generators (src/dashboards/developer/components/api-keys/apiReference.ts).
// Run: npm run test:api-docs   (Node 22+, no extra dependencies)
import assert from "node:assert/strict";
import { test } from "node:test";
import {
  ENDPOINTS,
  ERRORS,
  LANGUAGES,
  buildUrl,
  phpLiteral,
  pyLiteral,
  shape,
  snippet,
} from "../src/dashboards/developer/components/api-keys/apiReference.ts";

const BASE = "https://api.example.com";
const byId = (id: string) => ENDPOINTS.find((e) => e.id === id)!;
const urlOf = (id: string, pathId = "") => {
  const e = byId(id);
  return buildUrl(BASE, e, pathId, Object.fromEntries((e.query ?? []).map((q) => [q.name, q.def ?? ""])));
};

test("every endpoint is a /v1 route with a known scope", () => {
  const scopes = new Set(["tickets:read", "tickets:write", "customers:read", "customers:write", "knowledge:read"]);
  for (const e of ENDPOINTS) {
    assert.match(e.path, /^\/v1\//, e.id);
    assert.ok(scopes.has(e.scope), `${e.id}: ${e.scope}`);
    assert.equal(e.pathParam !== undefined, e.path.includes("{"), e.id);
    if (e.method === "GET") assert.equal(e.body, undefined, `${e.id}: GET with a body`);
    for (const code of e.errors) assert.ok(ERRORS.some((x) => x.status === code), `${e.id}: ${code} undocumented`);
  }
  assert.equal(new Set(ENDPOINTS.map((e) => e.id)).size, ENDPOINTS.length);
});

test("buildUrl fills and encodes the path id, drops empty query values", () => {
  assert.equal(buildUrl(`${BASE}/`, byId("ticket-get"), "TKT-1/../x", {}), `${BASE}/v1/tickets/TKT-1%2F..%2Fx`);
  assert.equal(buildUrl(BASE, byId("ticket-get"), "", {}), `${BASE}/v1/tickets/{ticket_id}`);
  assert.equal(
    buildUrl(BASE, byId("customer-list"), "", { search: "a b&c", external_id: " ", page: "2" }),
    `${BASE}/v1/customers?search=a+b%26c&page=2`,
  );
});

test("every snippet sends the key from RELAYAI_API_KEY and never a literal key", () => {
  const read = { "cURL": "$RELAYAI_API_KEY", "Node.js": "process.env.RELAYAI_API_KEY",
    "Python": 'os.environ["RELAYAI_API_KEY"]', "PHP": "getenv('RELAYAI_API_KEY')", "Go": 'os.Getenv("RELAYAI_API_KEY")' };
  for (const e of ENDPOINTS) {
    for (const lang of LANGUAGES) {
      const code = snippet(e, lang, urlOf(e.id, "ID-1"), e.body);
      assert.ok(code.includes(read[lang]), `${e.id}/${lang}`);
      assert.ok(!/relayai_(live|test)_[A-Za-z0-9]/.test(code), `${e.id}/${lang} contains a key`);
      assert.ok(code.includes(urlOf(e.id, "ID-1")), `${e.id}/${lang} url`);
      assert.equal(code.includes("Idempotency-Key"), !!e.idempotent, `${e.id}/${lang} idempotency`);
      // requests sets Content-Type itself for json=; every other language sends it explicitly.
      const sendsJson = lang === "Python" ? /\n {4}json=/.test(code) : /application\/json/.test(code);
      assert.equal(sendsJson, e.body !== undefined, `${e.id}/${lang} JSON body`);
    }
  }
});

test("cURL escapes single quotes in the body", () => {
  const code = snippet(byId("kb-search"), "cURL", urlOf("kb-search"), { query: "it's" });
  assert.ok(code.includes(`-d '{"query":"it'\\''s"}'`), code);
});

test("Python literals use True/False/None and keep strings intact", () => {
  assert.equal(pyLiteral({ a: true, b: null, c: "x: true" }, 0), '{\n    "a": True,\n    "b": None,\n    "c": "x: true",\n}');
  assert.equal(pyLiteral([], 0), "[]");
});

test("PHP literals: empty objects stay objects, quotes and backslashes are escaped", () => {
  assert.equal(phpLiteral({}, 0), "new \\stdClass()");
  assert.equal(phpLiteral({ k: "it's \\ ok" }, 0), "[\n    'k' => 'it\\'s \\\\ ok',\n]");
});

test("Go imports exactly what each snippet uses", () => {
  for (const e of ENDPOINTS) {
    const code = snippet(e, "Go", urlOf(e.id, "ID-1"), e.body);
    const imports = [...code.matchAll(/^\t"([^"]+)"$/gm)].map((m) => m[1]);
    const uses: Record<string, RegExp> = {
      "bytes": /bytes\./, "crypto/rand": /rand\./, "encoding/hex": /hex\./, "encoding/json": /json\./,
      "fmt": /fmt\./, "io": /io\./, "log": /log\./, "net/http": /http\./, "os": /os\./, "time": /time\./,
    };
    for (const i of imports) assert.ok(uses[i].test(code.split(")\n\nfunc main")[1]), `${e.id}: unused import ${i}`);
    for (const [i, re] of Object.entries(uses)) {
      if (re.test(code.split(")\n\nfunc main")[1])) assert.ok(imports.includes(i), `${e.id}: missing import ${i}`);
    }
    const outsideRawStrings = code.replace(/`[^`]*`/g, "``");
    assert.ok(!/^ +\S/m.test(outsideRawStrings), `${e.id}: Go code is indented with tabs`);
  }
});

test("Go falls back to a quoted string when the body contains a backtick", () => {
  const code = snippet(byId("kb-search"), "Go", urlOf("kb-search"), { query: "a`b" });
  assert.ok(code.includes('payload := []byte("{\\n  \\"query\\": \\"a`b\\"\\n}")'), code);
});

test("shape lists nested keys and uses the first array item", () => {
  assert.deepEqual(shape({ a: 1, b: { c: 2 }, d: [{ e: 3 }], metadata: { x: 1 } }), ["a", "b", "b.c", "d", "d[].e", "metadata"]);
  assert.deepEqual(shape([]), ["[]"]);
});
