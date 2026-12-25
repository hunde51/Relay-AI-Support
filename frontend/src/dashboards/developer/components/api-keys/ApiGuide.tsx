import { useMemo, useState } from "react";
import { Check, Copy, Eye, EyeOff, Loader2, RefreshCw, Send } from "lucide-react";
import { API_BASE_URL } from "@/lib/api/client";
import { cn } from "@/lib/utils";

// ── Endpoint catalogue ───────────────────────────────────────────────────────
// Every entry is a real /v1 route (backend/app/api/external.py) with the scope it checks,
// its real query parameters and limits, and a body the server accepts as-is.

type QueryField = {
  name: string;
  placeholder?: string;
  options?: readonly string[];
  def?: string;
};

type Endpoint = {
  id: string;
  method: "GET" | "POST" | "PATCH";
  /** Path template; `{ticket_id}` / `{customer_id}` are filled from the form. */
  path: string;
  pathParam?: { name: "ticket_id" | "customer_id"; source: "ticket" | "customer"; example: string };
  scope: string;
  label: string;
  query?: QueryField[];
  body?: Record<string, unknown>;
  idempotent?: boolean;
  /** A successful response returns this kind of object; its id is offered to later requests. */
  produces?: "ticket" | "customer";
  /** One line on behaviour that isn't obvious from the path. */
  note?: string;
};

const ENDPOINTS: Endpoint[] = [
  {
    id: "ticket-create",
    method: "POST",
    path: "/v1/tickets",
    scope: "tickets:write",
    label: "Create a ticket",
    idempotent: true,
    produces: "ticket",
    body: {
      title: "Cannot sign in",
      message: "I get an error after entering my password.",
      priority: "high",
      category: "account",
      customer: { email: "jane@example.com", name: "Jane Doe" },
    },
  },
  {
    id: "ticket-get",
    method: "GET",
    path: "/v1/tickets/{ticket_id}",
    pathParam: { name: "ticket_id", source: "ticket", example: "TKT-…" },
    scope: "tickets:read",
    label: "Get a ticket",
  },
  {
    id: "ticket-messages",
    method: "GET",
    path: "/v1/tickets/{ticket_id}/messages",
    pathParam: { name: "ticket_id", source: "ticket", example: "TKT-…" },
    scope: "tickets:read",
    label: "Ticket conversation",
    note: "Replies from agents, AI and the customer, oldest first. The opening text is the ticket's message field.",
    query: [
      { name: "page", def: "1" },
      { name: "page_size", def: "25", placeholder: "1–100" },
    ],
  },
  {
    id: "kb-search",
    method: "POST",
    path: "/v1/knowledge/search",
    scope: "knowledge:read",
    label: "Search knowledge (RAG)",
    note: "Returns the best-matching passages from processed documents, with citations. top_k: 1–20.",
    body: { query: "How long do refunds take?", top_k: 5 },
  },
  {
    id: "kb-docs",
    method: "GET",
    path: "/v1/knowledge/documents",
    scope: "knowledge:read",
    label: "List documents",
  },
  {
    id: "customer-create",
    method: "POST",
    path: "/v1/customers",
    scope: "customers:write",
    label: "Create a customer",
    produces: "customer",
    note: "201 when created; 200 with the existing customer if the email is already known.",
    body: {
      email: "jane@example.com",
      name: "Jane Doe",
      company: "Acme Inc",
      external_id: "user_123",
    },
  },
  {
    id: "customer-list",
    method: "GET",
    path: "/v1/customers",
    scope: "customers:read",
    label: "List customers",
    query: [
      { name: "search", placeholder: "name or email" },
      { name: "external_id", placeholder: "your user id" },
      { name: "status", def: "active", options: ["active", "archived", "merged", "erased", "all"] },
      { name: "page", def: "1" },
      { name: "page_size", def: "25", placeholder: "1–100" },
    ],
  },
  {
    id: "customer-get",
    method: "GET",
    path: "/v1/customers/{customer_id}",
    pathParam: { name: "customer_id", source: "customer", example: "CUS-…" },
    scope: "customers:read",
    label: "Get a customer",
  },
  {
    id: "customer-update",
    method: "PATCH",
    path: "/v1/customers/{customer_id}",
    pathParam: { name: "customer_id", source: "customer", example: "CUS-…" },
    scope: "customers:write",
    label: "Update a customer",
    produces: "customer",
    note: "Only the fields you send change.",
    body: { company: "Acme Corporation" },
  },
];

const BASE = API_BASE_URL.replace(/\/$/, "");
const LANGUAGES = ["cURL", "Node.js", "Python"] as const;
type Language = (typeof LANGUAGES)[number];

const METHOD_CLS: Record<Endpoint["method"], string> = {
  GET: "text-[var(--tone-api)]",
  POST: "text-[var(--tone-company)]",
  PATCH: "text-[var(--tone-tickets)]",
};

// Headers worth surfacing from a /v1 response (exposed by the API's CORS policy).
const SHOWN_HEADERS = [
  "x-request-id",
  "x-ratelimit-limit",
  "x-ratelimit-remaining",
  "x-ratelimit-scope",
  "retry-after",
  "idempotent-replay",
];

const ERRORS: [string, string][] = [
  ["401", "Missing, invalid, expired or revoked key"],
  ["403", "Key lacks the endpoint's scope, or the company is suspended"],
  ["404", "Not found in this key's environment (test keys only see test data)"],
  ["422", "Invalid fields; field_errors names each one"],
  ["429", "Rate limit (see X-RateLimit-Limit) or monthly quota; wait Retry-After seconds"],
  ["503", "Search temporarily unavailable; retry"],
];

// ── Helpers ──────────────────────────────────────────────────────────────────

function newIdempotencyKey(): string {
  return typeof crypto !== "undefined" && "randomUUID" in crypto
    ? crypto.randomUUID()
    : `${Date.now().toString(16)}-${Math.random().toString(16).slice(2)}`;
}

function keyEnvironment(key: string): "test" | "live" | "unknown" | null {
  const k = key.trim();
  if (!k) return null;
  if (k.startsWith("relayai_test_")) return "test";
  if (k.startsWith("relayai_live_")) return "live";
  return "unknown";
}

type Values = { pathId: string; query: Record<string, string>; body: string };

function defaults(e: Endpoint): Values {
  return {
    pathId: "",
    query: Object.fromEntries((e.query ?? []).map((q) => [q.name, q.def ?? ""])),
    body: e.body ? JSON.stringify(e.body, null, 2) : "",
  };
}

function buildUrl(e: Endpoint, v: Values, pathId: string): string {
  let path = e.path;
  if (e.pathParam) {
    path = path.replace(
      `{${e.pathParam.name}}`,
      pathId ? encodeURIComponent(pathId) : `{${e.pathParam.name}}`,
    );
  }
  const qs = new URLSearchParams(
    Object.entries(v.query).filter(([, value]) => value.trim() !== ""),
  ).toString();
  return `${BASE}${path}${qs ? `?${qs}` : ""}`;
}

function parseBody(text: string): { value?: unknown; error?: string } {
  if (!text.trim()) return { error: "Body is required" };
  try {
    const value = JSON.parse(text);
    if (typeof value !== "object" || value === null || Array.isArray(value)) {
      return { error: "Body must be a JSON object" };
    }
    return { value };
  } catch (err) {
    return { error: `Invalid JSON: ${(err as Error).message}` };
  }
}

function snippet(e: Endpoint, lang: Language, url: string, body: unknown | undefined): string {
  const hasBody = body !== undefined;
  if (lang === "cURL") {
    const lines = [`curl -X ${e.method} "${url}"`, `  -H "X-API-Key: $RELAYAI_API_KEY"`];
    if (hasBody) lines.push(`  -H "Content-Type: application/json"`);
    if (e.idempotent) lines.push(`  -H "Idempotency-Key: $(uuidgen)"`);
    if (hasBody) lines.push(`  -d '${JSON.stringify(body).replace(/'/g, "'\\''")}'`);
    return lines.join(" \\\n");
  }
  if (lang === "Node.js") {
    const headers = [`    "X-API-Key": process.env.RELAYAI_API_KEY,`];
    if (hasBody) headers.push(`    "Content-Type": "application/json",`);
    if (e.idempotent) headers.push(`    "Idempotency-Key": crypto.randomUUID(),`);
    const json = hasBody ? JSON.stringify(body, null, 2).split("\n").join("\n  ") : "";
    return [
      `// Node 18+ (ES module)`,
      `const res = await fetch("${url}", {`,
      `  method: "${e.method}",`,
      `  headers: {`,
      ...headers,
      `  },`,
      ...(hasBody ? [`  body: JSON.stringify(${json}),`] : []),
      `});`,
      `if (!res.ok) throw new Error(\`RelayAI \${res.status}: \${await res.text()}\`);`,
      `const data = await res.json();`,
    ].join("\n");
  }
  const py = hasBody
    ? JSON.stringify(body, null, 4)
        .replace(/: true/g, ": True")
        .replace(/: false/g, ": False")
        .replace(/: null/g, ": None")
        .split("\n")
        .join("\n    ")
    : "";
  const headers = [`"X-API-Key": os.environ["RELAYAI_API_KEY"]`];
  if (e.idempotent) headers.push(`"Idempotency-Key": str(uuid.uuid4())`);
  return [
    e.idempotent ? "import os, uuid, requests" : "import os, requests",
    "",
    `res = requests.${e.method.toLowerCase()}(`,
    `    "${url}",`,
    `    headers={${headers.join(", ")}},`,
    ...(hasBody ? [`    json=${py},`] : []),
    `    timeout=10,`,
    `)`,
    `res.raise_for_status()`,
    `data = res.json()`,
  ].join("\n");
}

type Result =
  | {
      kind: "response";
      method: string;
      url: string;
      status: number;
      statusText: string;
      ms: number;
      headers: [string, string][];
      body: string;
    }
  | { kind: "network"; url: string; message: string };

// ── Small pieces ─────────────────────────────────────────────────────────────

function CopyButton({ text, label }: { text: string; label: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <button
      type="button"
      onClick={() =>
        void navigator.clipboard.writeText(text).then(() => {
          setCopied(true);
          setTimeout(() => setCopied(false), 1500);
        })
      }
      className="inline-flex items-center gap-1 rounded px-1.5 py-1 text-xs text-muted-foreground hover:bg-accent hover:text-foreground"
      aria-label={label}
    >
      {copied ? <Check className="h-3.5 w-3.5" /> : <Copy className="h-3.5 w-3.5" />}
      {copied ? "Copied" : "Copy"}
    </button>
  );
}

function Segmented<T extends string>({
  value,
  options,
  onChange,
  label,
}: {
  value: T;
  options: readonly T[];
  onChange: (v: T) => void;
  label: string;
}) {
  return (
    <div
      role="tablist"
      aria-label={label}
      className="inline-flex rounded-md border border-border p-0.5"
    >
      {options.map((o) => (
        <button
          key={o}
          type="button"
          role="tab"
          aria-selected={value === o}
          onClick={() => onChange(o)}
          className={cn(
            "rounded px-2 py-0.5 text-xs",
            value === o
              ? "bg-accent font-medium text-foreground"
              : "text-muted-foreground hover:text-foreground",
          )}
        >
          {o}
        </button>
      ))}
    </div>
  );
}

const inputCls =
  "w-full rounded-md border border-input bg-background px-2.5 py-1.5 font-mono text-xs outline-none placeholder:text-muted-foreground/60 focus-visible:border-ring focus-visible:ring-1 focus-visible:ring-ring";

function statusTone(status: number) {
  if (status < 300) return "text-success border-success/40";
  if (status < 500) return "text-[var(--tone-warning)] border-[var(--tone-warning)]/40";
  return "text-destructive border-destructive/40";
}

function ResponseView({ result }: { result: Result | null }) {
  if (!result) {
    return (
      <p className="py-10 text-center text-xs text-muted-foreground">
        Send the request to see the live response.
      </p>
    );
  }
  if (result.kind === "network") {
    return (
      <div role="alert" className="rounded-md border border-destructive/40 p-3 text-xs">
        <div className="font-medium text-destructive">Could not reach the API</div>
        <div className="mt-1 text-muted-foreground">
          {result.message}. Check that {BASE} is running and reachable from this browser.
        </div>
      </div>
    );
  }
  return (
    <div className="space-y-2" aria-live="polite">
      <div className="flex flex-wrap items-center gap-2 text-xs">
        <span
          className={cn(
            "rounded border px-1.5 py-0.5 font-mono font-semibold",
            statusTone(result.status),
          )}
        >
          {result.status} {result.statusText}
        </span>
        <span className="text-muted-foreground">{result.ms} ms</span>
        <span className="truncate font-mono text-muted-foreground">
          {result.method} {result.url.replace(BASE, "")}
        </span>
      </div>
      {result.headers.length > 0 && (
        <dl className="flex flex-wrap gap-x-4 gap-y-1 font-mono text-[11px]">
          {result.headers.map(([k, v]) => (
            <div key={k} className="flex gap-1">
              <dt className="text-muted-foreground">{k}:</dt>
              <dd>{v}</dd>
            </div>
          ))}
        </dl>
      )}
      <div className="relative rounded-md border border-border bg-background">
        <div className="absolute right-1.5 top-1.5">
          <CopyButton text={result.body} label="Copy response" />
        </div>
        <pre className="max-h-96 overflow-auto p-3 pr-20 font-mono text-xs leading-relaxed">
          <code>{result.body || "(empty body)"}</code>
        </pre>
      </div>
    </div>
  );
}

// ── The guide + console ──────────────────────────────────────────────────────

export function ApiGuide({
  apiKey,
  onApiKeyChange,
  onCreateKey,
}: {
  apiKey: string;
  onApiKeyChange: (key: string) => void;
  onCreateKey?: () => void;
}) {
  const [showKey, setShowKey] = useState(false);
  const [endpointId, setEndpointId] = useState(ENDPOINTS[0].id);
  const [values, setValues] = useState<Record<string, Values>>({});
  const [ids, setIds] = useState<{ ticket?: string; customer?: string }>({});
  const [idempotencyKey, setIdempotencyKey] = useState(newIdempotencyKey);
  const [lang, setLang] = useState<Language>("cURL");
  const [view, setView] = useState<"Code" | "Response">("Code");
  const [sending, setSending] = useState(false);
  const [result, setResult] = useState<Result | null>(null);

  const endpoint = ENDPOINTS.find((e) => e.id === endpointId) ?? ENDPOINTS[0];
  const v = values[endpoint.id] ?? defaults(endpoint);
  const pathId = endpoint.pathParam ? v.pathId || ids[endpoint.pathParam.source] || "" : "";
  const url = buildUrl(endpoint, v, pathId);
  const parsed = endpoint.body ? parseBody(v.body) : {};
  const env = keyEnvironment(apiKey);
  const code = useMemo(
    () => snippet(endpoint, lang, url, endpoint.body ? (parsed.value ?? endpoint.body) : undefined),
    [endpoint, lang, url, parsed.value],
  );

  const blocker = !apiKey.trim()
    ? "Paste an API key first"
    : endpoint.pathParam && !pathId
      ? `Enter a ${endpoint.pathParam.name}`
      : parsed.error
        ? parsed.error
        : null;

  function update(patch: Partial<Values>) {
    setValues((all) => ({ ...all, [endpoint.id]: { ...v, ...patch } }));
  }

  async function send() {
    if (blocker) return;
    setSending(true);
    setView("Response");
    const headers: Record<string, string> = { "X-API-Key": apiKey.trim() };
    if (endpoint.body) headers["Content-Type"] = "application/json";
    if (endpoint.idempotent) headers["Idempotency-Key"] = idempotencyKey;
    const started = performance.now();
    try {
      const res = await fetch(url, {
        method: endpoint.method,
        headers,
        body: endpoint.body ? JSON.stringify(parsed.value) : undefined,
      });
      const text = await res.text();
      let body = text;
      let json: unknown = undefined;
      try {
        json = JSON.parse(text);
        body = JSON.stringify(json, null, 2);
      } catch {
        /* not JSON: show as text */
      }
      setResult({
        kind: "response",
        method: endpoint.method,
        url,
        status: res.status,
        statusText: res.statusText,
        ms: Math.round(performance.now() - started),
        headers: SHOWN_HEADERS.flatMap((h) => {
          const value = res.headers.get(h);
          return value ? [[h, value] as [string, string]] : [];
        }),
        body,
      });
      const id = (json as { id?: unknown } | undefined)?.id;
      const produced = endpoint.produces;
      if (res.ok && produced && typeof id === "string") {
        setIds((all) => ({ ...all, [produced]: id }));
        // A fresh object replaces any id typed by hand, so the next request uses it.
        setValues((all) =>
          Object.fromEntries(
            Object.entries(all).map(([eid, val]) => {
              const target = ENDPOINTS.find((x) => x.id === eid);
              return [eid, target?.pathParam?.source === produced ? { ...val, pathId: "" } : val];
            }),
          ),
        );
      }
    } catch (err) {
      setResult({ kind: "network", url, message: (err as Error).message || "Network error" });
    } finally {
      setSending(false);
    }
  }

  return (
    <section aria-labelledby="api-guide" className="rounded-lg border border-border bg-card">
      <header className="border-b border-border px-4 py-3">
        <h2 id="api-guide" className="text-sm font-semibold">
          How to use the API
        </h2>
      </header>

      {/* Setup */}
      <div className="grid grid-cols-1 gap-px bg-border md:grid-cols-3">
        <div className="bg-card p-4">
          <div className="text-xs text-muted-foreground">1 · Base URL</div>
          <div className="mt-1.5 flex items-center justify-between gap-2 rounded-md border border-border bg-background px-2.5 py-1">
            <code className="truncate font-mono text-xs">{BASE}/v1</code>
            <CopyButton text={`${BASE}/v1`} label="Copy base URL" />
          </div>
        </div>
        <div className="bg-card p-4">
          <div className="flex items-center justify-between text-xs text-muted-foreground">
            <label htmlFor="console-key">2 · API key (X-API-Key header)</label>
            {env && (
              <span
                className={cn(
                  "rounded border px-1.5 text-[10px] font-medium",
                  env === "test"
                    ? "border-[var(--tone-warning)]/50 text-[var(--tone-warning)]"
                    : env === "live"
                      ? "border-success/50 text-success"
                      : "border-destructive/50 text-destructive",
                )}
              >
                {env === "unknown" ? "unrecognized" : env}
              </span>
            )}
          </div>
          <div className="mt-1.5 flex items-center gap-1 rounded-md border border-input bg-background pr-1 focus-within:border-ring">
            <input
              id="console-key"
              type={showKey ? "text" : "password"}
              value={apiKey}
              onChange={(e) => onApiKeyChange(e.target.value)}
              placeholder="relayai_test_…"
              autoComplete="off"
              spellCheck={false}
              className="min-w-0 flex-1 bg-transparent px-2.5 py-1.5 font-mono text-xs outline-none placeholder:text-muted-foreground/60"
            />
            <button
              type="button"
              onClick={() => setShowKey((s) => !s)}
              className="rounded p-1 text-muted-foreground hover:text-foreground"
              aria-label={showKey ? "Hide key" : "Show key"}
            >
              {showKey ? <EyeOff className="h-3.5 w-3.5" /> : <Eye className="h-3.5 w-3.5" />}
            </button>
          </div>
          <p className="mt-1 text-[11px] text-muted-foreground">
            {env === "live"
              ? "Live key: requests create real data and count toward your quota."
              : env === "unknown"
                ? "Keys start with relayai_test_ or relayai_live_."
                : "Kept in this tab only. Use a test key to experiment."}
            {!apiKey && onCreateKey && (
              <>
                {" "}
                <button
                  type="button"
                  onClick={onCreateKey}
                  className="text-primary hover:underline"
                >
                  Create a key
                </button>
              </>
            )}
          </p>
        </div>
        <div className="bg-card p-4">
          <div className="text-xs text-muted-foreground">
            3 · On your server, read it from the environment
          </div>
          <div className="mt-1.5 flex items-center justify-between gap-2 rounded-md border border-border bg-background px-2.5 py-1">
            <code className="truncate font-mono text-xs">RELAYAI_API_KEY=relayai_live_…</code>
            <CopyButton text="RELAYAI_API_KEY=" label="Copy variable name" />
          </div>
        </div>
      </div>

      {/* Console */}
      <div className="grid grid-cols-1 border-t border-border lg:grid-cols-[240px_1fr]">
        <nav
          aria-label="Endpoints"
          className="border-b border-border p-2 lg:border-b-0 lg:border-r"
        >
          <ul className="space-y-0.5">
            {ENDPOINTS.map((e) => (
              <li key={e.id}>
                <button
                  type="button"
                  onClick={() => {
                    setEndpointId(e.id);
                    setView("Code");
                    setResult(null);
                  }}
                  aria-pressed={e.id === endpoint.id}
                  className={cn(
                    "flex w-full items-center gap-2 rounded-md px-2 py-1.5 text-left text-sm",
                    e.id === endpoint.id
                      ? "bg-accent text-foreground"
                      : "text-muted-foreground hover:bg-accent/60 hover:text-foreground",
                  )}
                >
                  <span
                    className={cn(
                      "w-11 shrink-0 font-mono text-[11px] font-semibold",
                      METHOD_CLS[e.method],
                    )}
                  >
                    {e.method}
                  </span>
                  <span className="truncate">{e.label}</span>
                </button>
              </li>
            ))}
          </ul>
        </nav>

        <div className="min-w-0 space-y-3 p-4">
          {/* Request line */}
          <div className="flex flex-wrap items-center gap-2">
            <div className="flex min-w-0 basis-full items-center gap-2 rounded-md border border-border bg-background px-2.5 py-1.5 font-mono text-xs sm:basis-0 sm:flex-1">
              <span className={cn("font-semibold", METHOD_CLS[endpoint.method])}>
                {endpoint.method}
              </span>
              <span className="truncate" title={url}>
                {url.replace(BASE, "")}
              </span>
            </div>
            <span className="rounded border border-border px-1.5 py-0.5 font-mono text-[11px] text-muted-foreground">
              {endpoint.scope}
            </span>
            <button
              type="button"
              onClick={() => void send()}
              disabled={!!blocker || sending}
              title={blocker ?? undefined}
              className="inline-flex items-center gap-1.5 rounded-md bg-primary px-3 py-1.5 text-xs font-medium text-primary-foreground disabled:opacity-50"
            >
              {sending ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <Send className="h-3.5 w-3.5" />
              )}
              Send request
            </button>
          </div>
          {endpoint.note && <p className="text-xs text-muted-foreground">{endpoint.note}</p>}
          {blocker && apiKey && <p className="text-[11px] text-muted-foreground">{blocker}</p>}

          {/* Parameters */}
          {(endpoint.pathParam || endpoint.query || endpoint.idempotent) && (
            <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 xl:grid-cols-3">
              {endpoint.pathParam && (
                <label className="space-y-1">
                  <span className="font-mono text-[11px] text-muted-foreground">
                    {endpoint.pathParam.name} <span className="text-destructive">*</span>
                  </span>
                  <input
                    value={v.pathId || ids[endpoint.pathParam.source] || ""}
                    onChange={(e) => update({ pathId: e.target.value })}
                    placeholder={endpoint.pathParam.example}
                    className={inputCls}
                  />
                </label>
              )}
              {endpoint.query?.map((q) => (
                <label key={q.name} className="space-y-1">
                  <span className="font-mono text-[11px] text-muted-foreground">{q.name}</span>
                  {q.options ? (
                    <select
                      value={v.query[q.name] ?? ""}
                      onChange={(e) => update({ query: { ...v.query, [q.name]: e.target.value } })}
                      className={inputCls}
                    >
                      {q.options.map((o) => (
                        <option key={o}>{o}</option>
                      ))}
                    </select>
                  ) : (
                    <input
                      value={v.query[q.name] ?? ""}
                      onChange={(e) => update({ query: { ...v.query, [q.name]: e.target.value } })}
                      placeholder={q.placeholder}
                      className={inputCls}
                    />
                  )}
                </label>
              ))}
              {endpoint.idempotent && (
                <label className="space-y-1">
                  <span className="font-mono text-[11px] text-muted-foreground">
                    Idempotency-Key header
                  </span>
                  <div className="flex gap-1">
                    <input
                      value={idempotencyKey}
                      onChange={(e) => setIdempotencyKey(e.target.value)}
                      className={inputCls}
                    />
                    <button
                      type="button"
                      onClick={() => setIdempotencyKey(newIdempotencyKey())}
                      className="rounded-md border border-input px-2 text-muted-foreground hover:text-foreground"
                      aria-label="New idempotency key"
                      title="New key (the same key replays the first ticket for 24 h)"
                    >
                      <RefreshCw className="h-3.5 w-3.5" />
                    </button>
                  </div>
                </label>
              )}
            </div>
          )}

          {endpoint.body && (
            <label className="block space-y-1">
              <span className="flex items-center justify-between font-mono text-[11px] text-muted-foreground">
                JSON body
                <button
                  type="button"
                  onClick={() => update({ body: JSON.stringify(endpoint.body, null, 2) })}
                  className="font-sans hover:text-foreground"
                >
                  Reset
                </button>
              </span>
              <textarea
                value={v.body}
                onChange={(e) => update({ body: e.target.value })}
                rows={Math.min(12, v.body.split("\n").length + 1)}
                spellCheck={false}
                aria-invalid={!!parsed.error}
                className={cn(
                  inputCls,
                  "resize-y leading-relaxed",
                  parsed.error && "border-destructive",
                )}
              />
              {parsed.error && <span className="text-[11px] text-destructive">{parsed.error}</span>}
            </label>
          )}

          {/* Output */}
          <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
            <Segmented
              value={view}
              options={["Code", "Response"] as const}
              onChange={setView}
              label="Output"
            />
            {view === "Code" && (
              <Segmented value={lang} options={LANGUAGES} onChange={setLang} label="Language" />
            )}
          </div>
          {view === "Code" ? (
            <div className="relative rounded-md border border-border bg-background">
              <div className="absolute right-1.5 top-1.5">
                <CopyButton text={code} label="Copy code" />
              </div>
              <pre className="overflow-x-auto p-3 pr-20 font-mono text-xs leading-relaxed">
                <code>{code}</code>
              </pre>
            </div>
          ) : (
            <ResponseView result={result} />
          )}
        </div>
      </div>

      <div className="border-t border-border p-4">
        <h3 className="text-xs font-medium text-muted-foreground">Errors</h3>
        <dl className="mt-2 grid grid-cols-1 gap-x-6 gap-y-1.5 text-xs sm:grid-cols-2 xl:grid-cols-3">
          {ERRORS.map(([status, text]) => (
            <div key={status} className="flex gap-2">
              <dt className="w-8 shrink-0 font-mono font-semibold">{status}</dt>
              <dd className="text-muted-foreground">{text}</dd>
            </div>
          ))}
        </dl>
      </div>
    </section>
  );
}
