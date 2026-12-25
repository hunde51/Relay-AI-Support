// Runs every documented example (10 endpoints × cURL, Node.js, Python, PHP, Go) against a running
// RelayAI backend, and compares each documented example response with the real one.
//
//   RELAYAI_API_KEY=relayai_test_… RELAYAI_API_URL=http://localhost:8000 npm run verify:api-docs [-- cURL,Python]
//
// Use a TEST key with every scope: the run creates test tickets and customers. Needs curl, node,
// python3 (+ requests), php (+ curl) and go (or docker, which runs golang:1.23-alpine) for the
// languages you select. Requests are paced to stay under the 30/min test-key rate limit.
import { spawnSync } from "node:child_process";
import { mkdirSync, mkdtempSync, readFileSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { ENDPOINTS, LANGUAGES, buildUrl, shape, snippet } from "../src/dashboards/developer/components/api-keys/apiReference.ts";

const KEY = process.env.RELAYAI_API_KEY ?? "";
const BASE = (process.env.RELAYAI_API_URL ?? "http://localhost:8000").replace(/\/$/, "");
if (!KEY.startsWith("relayai_test_")) {
  console.error("Set RELAYAI_API_KEY to a test key (relayai_test_…) with every scope.");
  process.exit(2);
}
const langs = (process.argv[2] ? process.argv[2].split(",") : [...LANGUAGES]) as (typeof LANGUAGES)[number][];
const env = { ...process.env, RELAYAI_API_KEY: KEY };
const dir = mkdtempSync(join(tmpdir(), "relayai-docs-"));
const hasGo = spawnSync("go", ["version"]).status === 0;
const sleep = (ms: number) => Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, ms);

function run(lang: string, code: string, n: number): { status: number; data: unknown; err?: string } {
  let r;
  if (lang === "cURL") {
    r = spawnSync("bash", ["-c", `${code} -s -o "${dir}/curl.json" -w "%{http_code}"`], { env, encoding: "utf8" });
    try { return { status: Number(r.stdout), data: JSON.parse(readFileSync(`${dir}/curl.json`, "utf8")) }; }
    catch { return { status: 0, data: null, err: r.stderr }; }
  }
  if (lang === "Node.js") {
    writeFileSync(`${dir}/n${n}.mjs`, `${code}\nconsole.log(JSON.stringify({ status: res.status, data }));\n`);
    r = spawnSync("node", [`${dir}/n${n}.mjs`], { env, encoding: "utf8" });
  } else if (lang === "Python") {
    writeFileSync(`${dir}/p${n}.py`, `${code}\nimport json as _j\nprint(_j.dumps({"status": res.status_code, "data": data}))\n`);
    r = spawnSync("python3", ["-I", `${dir}/p${n}.py`], { env, encoding: "utf8" });
  } else if (lang === "PHP") {
    writeFileSync(`${dir}/h${n}.php`, `${code}\necho json_encode(['status' => $status, 'data' => $data]), "\\n";\n`);
    r = spawnSync("php", [`${dir}/h${n}.php`], { env, encoding: "utf8" });
  } else {
    const d = `${dir}/go${n}`;
    mkdirSync(d, { recursive: true });
    writeFileSync(`${d}/main.go`, code.replace("\tfmt.Println(data)",
      '\tout, _ := json.Marshal(map[string]any{"status": res.StatusCode, "data": data})\n\tfmt.Println(string(out))') + "\n");
    r = hasGo
      ? spawnSync("go", ["run", "main.go"], { env, cwd: d, encoding: "utf8" })
      : spawnSync("docker", ["run", "--rm", "--network", "host", "-e", "RELAYAI_API_KEY", "-e", "GOCACHE=/tmp/c",
          "-v", `${d}:/src`, "-w", "/src", "golang:1.23-alpine", "go", "run", "main.go"], { env, encoding: "utf8" });
  }
  const line = (r.stdout || "").trim().split("\n").pop() || "";
  try { const j = JSON.parse(line); return { status: j.status, data: j.data }; }
  catch { return { status: 0, data: null, err: (r.stderr || r.stdout || "").slice(-400) }; }
}

let failures = 0;
let n = 0;
for (const lang of langs) {
  const ids: Record<string, string> = {};
  for (const e of ENDPOINTS) {
    const pathId = e.pathParam ? ids[e.pathParam.source] ?? "" : "";
    const query = Object.fromEntries((e.query ?? []).map((q) => [q.name, q.def ?? ""]));
    const started = Date.now();
    const out = run(lang, snippet(e, lang, buildUrl(BASE, e, pathId, query), e.body), n++);
    const ok = out.status >= 200 && out.status < 300;
    let note = out.err ? ` ${out.err}` : "";
    if (ok) {
      const id = (out.data as { id?: string } | null)?.id;
      if (e.produces && id) ids[e.produces] = id;
      const got = new Set(shape(out.data));
      const empty = [...got].filter((k) => k.endsWith("[]"));
      const want = new Set(shape(e.example));
      const undocumented = [...got].filter((k) => !want.has(k) && !empty.includes(k));
      const missing = [...want].filter((k) => !got.has(k) && !empty.some((p) => k.startsWith(`${p}.`)));
      if (undocumented.length || missing.length) {
        failures++;
        note = ` example differs: undocumented=${undocumented} not returned=${missing}`;
      }
    } else failures++;
    console.log(`${ok && !note ? "PASS" : "FAIL"} ${out.status} ${lang.padEnd(7)} ${e.method.padEnd(5)} ${e.label}${note}`);
    const wait = 2200 - (Date.now() - started);
    if (wait > 0) sleep(wait);
  }
}
console.log(failures ? `${failures} failed` : "All examples work and match their documented responses.");
process.exit(failures ? 1 : 0);
