import { useMemo, useState } from "react";
import { Link } from "@tanstack/react-router";
import { Check, Copy, Eye, EyeOff, Loader2, RefreshCw, Send, ShieldAlert } from "lucide-react";
import { API_BASE_URL } from "@/lib/api/client";
import { useAISettings, useKBDocuments, useUsageLimits } from "@/lib/queries";
import { cn } from "@/lib/utils";
import {
  ENDPOINTS,
  ERRORS,
  ERROR_EXAMPLE,
  GROUPS,
  LANGUAGES,
  buildUrl,
  snippet,
  type Endpoint,
  type Language,
} from "./apiReference";

const BASE = API_BASE_URL.replace(/\/$/, "");
const KEY_LIMIT = { live: 300, test: 30 }; // API_KEY_RATE_LIMIT_{PRODUCTION,TEST}_PER_MINUTE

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
      className="inline-flex flex-wrap rounded-md border border-border p-0.5"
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

function CodeBlock({ code, label, tall }: { code: string; label: string; tall?: boolean }) {
  return (
    <div className="relative rounded-md border border-border bg-background">
      <div className="absolute right-1.5 top-1.5">
        <CopyButton text={code} label={label} />
      </div>
      <pre
        className={cn(
          "overflow-auto p-3 pr-20 font-mono text-xs leading-relaxed",
          tall && "max-h-96",
        )}
      >
        <code>{code}</code>
      </pre>
    </div>
  );
}

const inputCls =
  "w-full rounded-md border border-input bg-background px-2.5 py-1.5 font-mono text-xs outline-none placeholder:text-muted-foreground/60 focus-visible:border-ring focus-visible:ring-1 focus-visible:ring-ring";

const linkCls = "text-primary hover:underline";

function statusTone(status: number) {
  if (status < 300) return "text-success border-success/40";
  if (status < 500) return "text-[var(--tone-warning)] border-[var(--tone-warning)]/40";
  return "text-destructive border-destructive/40";
}

function LiveResponse({ result }: { result: Result | null }) {
  if (!result) {
    return (
      <p className="rounded-md border border-dashed border-border py-10 text-center text-xs text-muted-foreground">
        Nothing sent yet. Press Send request to call the API with your key.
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
      <CodeBlock code={result.body || "(empty body)"} label="Copy response" tall />
    </div>
  );
}

// ── Integration steps, with the company's real state ─────────────────────────

function Step({
  n,
  title,
  status,
  done,
  action,
}: {
  n: number;
  title: string;
  status: string;
  done: boolean | null;
  action?: React.ReactNode;
}) {
  return (
    <li className="flex min-w-0 gap-2.5 bg-card p-3">
      <span
        className={cn(
          "mt-0.5 flex h-5 w-5 shrink-0 items-center justify-center rounded-full border text-[10px] font-semibold",
          done ? "border-success/50 text-success" : "border-border text-muted-foreground",
        )}
        aria-label={done ? "Done" : undefined}
      >
        {done ? <Check className="h-3 w-3" /> : n}
      </span>
      <div className="min-w-0">
        <div className="text-xs font-medium">{title}</div>
        <div className="mt-0.5 text-[11px] text-muted-foreground">{status}</div>
        {action && <div className="mt-1 text-[11px]">{action}</div>}
      </div>
    </li>
  );
}

function IntegrationSteps({
  activeKeys,
  onCreateKey,
}: {
  activeKeys: number;
  onCreateKey?: () => void;
}) {
  const docs = useKBDocuments();
  const ai = useAISettings();
  const searchable = (docs.data ?? []).filter((d) => d.status === "ingested");
  const liveDocs = searchable.filter((d) => d.environment === "production").length;
  const testDocs = searchable.length - liveDocs;
  const aiOnApi = ai.data
    ? ai.data.ai_enabled && ai.data.auto_trigger_channels.includes("api")
    : null;
  // Automatic mode (the default): the AI answers when sure enough, else the team does. Off: a person approves each draft.
  const autoSend =
    !!ai.data?.auto_execution_available &&
    !!ai.data?.auto_resolve_enabled &&
    !!ai.data?.auto_allowed_types.includes("customer_reply");

  return (
    <ol
      aria-label="Integration steps"
      className="grid grid-cols-1 gap-px bg-border sm:grid-cols-2 xl:grid-cols-5"
    >
      <Step
        n={1}
        title="Upload your knowledge"
        done={docs.data ? searchable.length > 0 : null}
        status={docs.data ? `Searchable: ${liveDocs} live · ${testDocs} test` : "Checking…"}
        action={
          <Link to="/knowledge-base" className={linkCls}>
            Knowledge
          </Link>
        }
      />
      <Step
        n={2}
        title="Let AI answer API tickets"
        done={aiOnApi}
        status={
          aiOnApi === null
            ? "Checking…"
            : aiOnApi
              ? autoSend
                ? `On: AI answers when ≥ ${Math.round(Number(ai.data?.human_approval_threshold ?? 0.7) * 100)}% sure, else hands over to your team`
                : "On: AI drafts from your knowledge; your team approves in Tickets"
              : "Off: tickets wait for your team"
        }
        action={
          <Link to="/settings" hash="section-ai" className={linkCls}>
            Settings → AI agents
          </Link>
        }
      />
      <Step
        n={3}
        title="Create an API key"
        done={activeKeys > 0}
        status={`${activeKeys} active · use a test key while you build`}
        action={
          onCreateKey && (
            <button type="button" onClick={onCreateKey} className={linkCls}>
              Create key
            </button>
          )
        }
      />
      <Step
        n={4}
        title="Call RelayAI from your backend"
        done={null}
        status="Key from RELAYAI_API_KEY; create tickets, add messages, search knowledge"
      />
      <Step
        n={5}
        title="Show replies to your customer"
        done={null}
        status="Read the ticket conversation, or receive webhooks"
        action={
          <Link to="/integrations" className={linkCls}>
            Webhooks
          </Link>
        }
      />
    </ol>
  );
}

// ── The guide + console ──────────────────────────────────────────────────────

const VIEWS = ["Code", "Example response", "Live response"] as const;
type View = (typeof VIEWS)[number];

export function ApiGuide({
  apiKey,
  onApiKeyChange,
  onCreateKey,
  activeKeys,
}: {
  apiKey: string;
  onApiKeyChange: (key: string) => void;
  onCreateKey?: () => void;
  activeKeys: number;
}) {
  const [showKey, setShowKey] = useState(false);
  const [endpointId, setEndpointId] = useState(ENDPOINTS[0].id);
  const [values, setValues] = useState<Record<string, Values>>({});
  const [ids, setIds] = useState<{ ticket?: string; customer?: string }>({});
  // One Idempotency-Key per endpoint; a changed request gets a fresh one (reusing a key for other
  // content is refused with 409 idempotency_key_reused), an unchanged resend replays.
  const [idemKeys, setIdemKeys] = useState<Record<string, string>>({});
  const [lang, setLang] = useState<Language>("cURL");
  const [view, setView] = useState<View>("Code");
  const [sending, setSending] = useState(false);
  const [result, setResult] = useState<Result | null>(null);
  const limits = useUsageLimits();

  const endpoint = ENDPOINTS.find((e) => e.id === endpointId) ?? ENDPOINTS[0];
  const v = values[endpoint.id] ?? defaults(endpoint);
  const pathId = endpoint.pathParam ? v.pathId || ids[endpoint.pathParam.source] || "" : "";
  const url = buildUrl(BASE, endpoint, pathId, v.query);
  const parsed = endpoint.body ? parseBody(v.body) : {};
  const env = keyEnvironment(apiKey);
  const code = useMemo(
    () => snippet(endpoint, lang, url, endpoint.body ? (parsed.value ?? endpoint.body) : undefined),
    [endpoint, lang, url, parsed.value],
  );

  const orgLimit = limits.data?.limits.api_rate_limit ?? null;
  const perMinute = (k: keyof typeof KEY_LIMIT) =>
    orgLimit ? Math.min(KEY_LIMIT[k], orgLimit) : KEY_LIMIT[k];
  const monthly = limits.data ? limits.data.limits.monthly_api_request_limit : undefined;
  const errorCodes = ["401", "403", ...endpoint.errors, "429"].sort();

  const blocker = !apiKey.trim()
    ? "Paste an API key first"
    : endpoint.pathParam && !pathId
      ? `Enter a ${endpoint.pathParam.name}`
      : parsed.error
        ? parsed.error
        : null;

  const idempotencyKey = idemKeys[endpoint.id] ?? "";
  const setIdempotencyKey = (value: string) =>
    setIdemKeys((all) => ({ ...all, [endpoint.id]: value }));

  function update(patch: Partial<Values>) {
    setValues((all) => ({ ...all, [endpoint.id]: { ...v, ...patch } }));
    if (endpoint.idempotent && (patch.body !== undefined || patch.pathId !== undefined)) {
      setIdempotencyKey(newIdempotencyKey());
    }
  }

  function selectEndpoint(id: string) {
    setEndpointId(id);
    setResult(null);
    setView((cur) => (cur === "Live response" ? "Code" : cur));
  }

  async function send() {
    if (blocker) return;
    setSending(true);
    setView("Live response");
    const headers: Record<string, string> = { "X-API-Key": apiKey.trim() };
    if (endpoint.body) headers["Content-Type"] = "application/json";
    if (endpoint.idempotent) {
      const key = idempotencyKey.trim() || newIdempotencyKey();
      if (!idempotencyKey.trim()) setIdempotencyKey(key);
      headers["Idempotency-Key"] = key;
    }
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

      <IntegrationSteps activeKeys={activeKeys} onCreateKey={onCreateKey} />

      {/* Setup */}
      <div className="grid grid-cols-1 gap-px border-t border-border bg-border md:grid-cols-3">
        <div className="bg-card p-4">
          <div className="text-xs text-muted-foreground">Base URL</div>
          <div className="mt-1.5 flex items-center justify-between gap-2 rounded-md border border-border bg-background px-2.5 py-1">
            <code className="truncate font-mono text-xs">{BASE}/v1</code>
            <CopyButton text={`${BASE}/v1`} label="Copy base URL" />
          </div>
          <p className="mt-1 text-[11px] text-muted-foreground">
            Send JSON bodies with <code className="font-mono">Content-Type: application/json</code>.
            Times are UTC.
          </p>
        </div>
        <div className="bg-card p-4">
          <div className="flex items-center justify-between text-xs text-muted-foreground">
            <label htmlFor="console-key">API key, sent as X-API-Key</label>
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
              ? "Live key: requests create real data and count toward your monthly quota."
              : env === "unknown"
                ? "Keys start with relayai_test_ or relayai_live_."
                : "For this console only: kept in this tab, never saved. Test keys see only test data."}
          </p>
        </div>
        <div className="bg-card p-4">
          <div className="text-xs text-muted-foreground">On your server</div>
          <div className="mt-1.5 flex items-center justify-between gap-2 rounded-md border border-border bg-background px-2.5 py-1">
            <code className="truncate font-mono text-xs">RELAYAI_API_KEY=relayai_live_…</code>
            <CopyButton text="RELAYAI_API_KEY=" label="Copy variable name" />
          </div>
          <p className="mt-1 flex gap-1 text-[11px] text-[var(--tone-warning)]">
            <ShieldAlert className="mt-px h-3 w-3 shrink-0" />
            Backend only. Never put a key in browser JavaScript, mobile apps or a public repository.
          </p>
        </div>
      </div>

      {/* Console */}
      <div className="grid grid-cols-1 border-t border-border lg:grid-cols-[240px_1fr]">
        <nav
          aria-label="Endpoints"
          className="border-b border-border p-2 lg:border-b-0 lg:border-r"
        >
          {GROUPS.map((g) => (
            <div key={g} className="mb-2 last:mb-0">
              <div className="px-2 pb-1 pt-1.5 text-[10px] font-medium uppercase tracking-wider text-muted-foreground">
                {g}
              </div>
              <ul className="space-y-0.5">
                {ENDPOINTS.filter((e) => e.group === g).map((e) => (
                  <li key={e.id}>
                    <button
                      type="button"
                      onClick={() => selectEndpoint(e.id)}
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
            </div>
          ))}
        </nav>

        <div className="min-w-0 space-y-3 p-4">
          {/* Request line */}
          <div className="flex flex-wrap items-center gap-2">
            <div className="flex min-w-0 basis-full items-center gap-2 rounded-md border border-border bg-background px-2.5 py-1.5 font-mono text-xs sm:flex-1 sm:basis-0">
              <span className={cn("font-semibold", METHOD_CLS[endpoint.method])}>
                {endpoint.method}
              </span>
              <span className="truncate" title={url}>
                {url.replace(BASE, "")}
              </span>
            </div>
            <span
              className="rounded border border-border px-1.5 py-0.5 font-mono text-[11px] text-muted-foreground"
              title="Scope the API key needs"
            >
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
          <p className="text-xs text-muted-foreground">{endpoint.summary}</p>
          {blocker && apiKey && <p className="text-[11px] text-muted-foreground">{blocker}</p>}

          {/* Parameter reference */}
          {endpoint.params.length > 0 && (
            <div className="overflow-x-auto rounded-md border border-border">
              <table className="w-full text-left text-[11px]">
                <thead className="text-muted-foreground">
                  <tr className="border-b border-border">
                    <th className="px-2.5 py-1.5 font-medium">Parameter</th>
                    <th className="px-2.5 py-1.5 font-medium">In</th>
                    <th className="px-2.5 py-1.5 font-medium">Type</th>
                    <th className="px-2.5 py-1.5 font-medium">Description</th>
                  </tr>
                </thead>
                <tbody>
                  {endpoint.params.map((p) => (
                    <tr key={`${p.in}-${p.name}`} className="border-b border-border last:border-0">
                      <td className="whitespace-nowrap px-2.5 py-1.5 font-mono">
                        {p.name}
                        {p.required && <span className="text-destructive"> *</span>}
                      </td>
                      <td className="px-2.5 py-1.5 text-muted-foreground">{p.in}</td>
                      <td className="px-2.5 py-1.5 font-mono text-muted-foreground">{p.type}</td>
                      <td className="px-2.5 py-1.5 text-muted-foreground">{p.description}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}

          {/* Inputs */}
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
                      placeholder="generated on send"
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
            <Segmented value={view} options={VIEWS} onChange={setView} label="Output" />
            {view === "Code" && (
              <Segmented value={lang} options={LANGUAGES} onChange={setLang} label="Language" />
            )}
          </div>
          {view === "Code" && <CodeBlock code={code} label="Copy code" />}
          {view === "Example response" && (
            <div className="space-y-1.5">
              <div className="flex flex-wrap items-center gap-2 text-xs">
                <span className="rounded border border-success/40 px-1.5 py-0.5 font-mono font-semibold text-success">
                  {endpoint.success}
                </span>
                <span className="text-muted-foreground">
                  Example: your ids, times and content will differ.
                </span>
              </div>
              <CodeBlock
                code={JSON.stringify(endpoint.example, null, 2)}
                label="Copy example"
                tall
              />
            </div>
          )}
          {view === "Live response" && <LiveResponse result={result} />}

          <p className="text-[11px] text-muted-foreground">
            Errors:{" "}
            {errorCodes.map((c, i) => (
              <span key={c}>
                {i > 0 && " · "}
                <a
                  href={`#api-error-${c}`}
                  className="font-mono hover:text-foreground hover:underline"
                >
                  {c}
                </a>
              </span>
            ))}
            {endpoint.paginated && " · Paginated (see Pagination)"}
          </p>
        </div>
      </div>

      {/* Reference */}
      <div className="grid grid-cols-1 gap-px border-t border-border bg-border lg:grid-cols-3">
        <div className="bg-card p-4">
          <h3 className="text-xs font-medium">Limits</h3>
          <ul className="mt-2 space-y-1 text-[11px] text-muted-foreground">
            <li>
              Per key: <span className="font-mono text-foreground">{perMinute("live")}</span>/min
              live, <span className="font-mono text-foreground">{perMinute("test")}</span>/min test
              {orgLimit ? `, within your plan's ${orgLimit}/min per environment` : ""}.
            </li>
            <li>
              Monthly quota, live keys only:{" "}
              <span className="font-mono text-foreground">
                {monthly === undefined
                  ? "…"
                  : monthly === null
                    ? "unlimited"
                    : `${monthly.toLocaleString()} requests`}
              </span>
              .
            </li>
            <li>
              Responses carry <span className="font-mono">X-RateLimit-Limit</span>,{" "}
              <span className="font-mono">X-RateLimit-Remaining</span> and{" "}
              <span className="font-mono">X-Request-Id</span> (quote it to support).
            </li>
          </ul>
        </div>
        <div className="bg-card p-4">
          <h3 className="text-xs font-medium">Pagination</h3>
          <p className="mt-2 text-[11px] text-muted-foreground">
            List customers and Ticket conversation take <span className="font-mono">page</span>{" "}
            (from 1) and <span className="font-mono">page_size</span> (1–100, default 25), and
            return <span className="font-mono">items</span>,{" "}
            <span className="font-mono">total</span>, <span className="font-mono">page</span>,{" "}
            <span className="font-mono">page_size</span> and{" "}
            <span className="font-mono">pages</span>. Fetch the next page while{" "}
            <span className="font-mono">page &lt; pages</span>.
          </p>
        </div>
        <div className="bg-card p-4">
          <h3 className="text-xs font-medium">Retries</h3>
          <ul className="mt-2 space-y-1 text-[11px] text-muted-foreground">
            <li>
              <span className="font-mono">429</span>: wait{" "}
              <span className="font-mono">Retry-After</span> seconds.{" "}
              <span className="font-mono">503</span> and network errors: back off 1 s, 2 s, 4 s.
            </li>
            <li>Other 4xx: fix the request; retrying unchanged won't help.</li>
            <li>
              Search answers in about a second; RelayAI gives the AI provider at most two 5 s tries,
              then answers <span className="font-mono">503</span>. Keep your client timeout above
              that (the examples use 30 s).
            </li>
            <li>
              Retrying a ticket or a message? Reuse its{" "}
              <span className="font-mono">Idempotency-Key</span> to get the first one back, never a
              duplicate.
            </li>
          </ul>
        </div>
      </div>

      <div className="border-t border-border p-4">
        <h3 className="text-xs font-medium">Errors</h3>
        <p className="mt-1 text-[11px] text-muted-foreground">
          Every error has an <span className="font-mono">error</span> object with the same shape:{" "}
          <span className="font-mono">code</span> (stable, use it in your code),{" "}
          <span className="font-mono">message</span>, <span className="font-mono">status</span> and{" "}
          <span className="font-mono">request_id</span>, plus{" "}
          <span className="font-mono">field_errors</span> (422),{" "}
          <span className="font-mono">scope</span> (403) or{" "}
          <span className="font-mono">retry_after</span> (429).{" "}
          <span className="font-mono">detail</span> is kept for older clients. Rows the selected
          endpoint never returns are dimmed.
        </p>
        <div className="mt-2">
          <CodeBlock code={JSON.stringify(ERROR_EXAMPLE, null, 2)} label="Copy error example" />
        </div>
        <div className="mt-2 overflow-x-auto">
          <table className="w-full min-w-[640px] text-left text-[11px]">
            <thead className="text-muted-foreground">
              <tr className="border-b border-border">
                <th className="py-1.5 pr-3 font-medium">Status</th>
                <th className="py-1.5 pr-3 font-medium">Meaning</th>
                <th className="py-1.5 pr-3 font-medium">error.code</th>
                <th className="py-1.5 font-medium">What to do</th>
              </tr>
            </thead>
            <tbody>
              {ERRORS.map((e) => (
                <tr
                  key={e.status}
                  id={`api-error-${e.status}`}
                  className={cn(
                    "scroll-mt-20 border-b border-border align-top last:border-0",
                    !errorCodes.includes(e.status) && "opacity-50",
                  )}
                >
                  <td className="py-1.5 pr-3 font-mono font-semibold">{e.status}</td>
                  <td className="py-1.5 pr-3 text-muted-foreground">{e.meaning}</td>
                  <td className="py-1.5 pr-3 font-mono text-muted-foreground">{e.codes}</td>
                  <td className="py-1.5 text-muted-foreground">{e.action}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    </section>
  );
}
