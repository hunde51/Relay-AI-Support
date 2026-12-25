import { useMemo, useState } from "react";
import { Link } from "@tanstack/react-router";
import { ArrowUpRight, Check, Copy, ShieldAlert } from "lucide-react";
import { API_BASE_URL } from "@/lib/api/client";
import { cn } from "@/lib/utils";
import {
  ENDPOINTS,
  GROUPS,
  LANGUAGES,
  exampleUrl,
  snippet,
  type Endpoint,
  type Language,
} from "@/lib/apiReference";

// Only what is needed to make a call: the code in five languages and the JSON body.
// Parameters, responses, errors, limits and retries live in the public docs (/docs/api-reference).

const BASE = API_BASE_URL.replace(/\/$/, "");

const METHOD_CLS: Record<Endpoint["method"], string> = {
  GET: "text-[var(--tone-api)]",
  POST: "text-[var(--tone-company)]",
  PATCH: "text-[var(--tone-tickets)]",
};

const linkCls = "inline-flex items-center gap-0.5 text-primary hover:underline";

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

export function ApiGuide() {
  const [endpointId, setEndpointId] = useState(ENDPOINTS[0].id);
  const [bodies, setBodies] = useState<Record<string, string>>({});
  const [lang, setLang] = useState<Language>("cURL");

  const endpoint = ENDPOINTS.find((e) => e.id === endpointId) ?? ENDPOINTS[0];
  const defaultBody = endpoint.body ? JSON.stringify(endpoint.body, null, 2) : "";
  const body = bodies[endpoint.id] ?? defaultBody;
  const parsed = endpoint.body ? parseBody(body) : {};
  const url = exampleUrl(BASE, endpoint);
  const code = useMemo(
    () => snippet(endpoint, lang, url, endpoint.body ? (parsed.value ?? endpoint.body) : undefined),
    [endpoint, lang, url, parsed.value],
  );
  const setBody = (text: string) => setBodies((all) => ({ ...all, [endpoint.id]: text }));

  return (
    <section aria-labelledby="api-guide" className="rounded-lg border border-border bg-card">
      <header className="flex flex-wrap items-center justify-between gap-2 border-b border-border px-4 py-3">
        <h2 id="api-guide" className="text-sm font-semibold">
          How to use the API
        </h2>
        <Link to="/docs/api-reference" className={cn(linkCls, "text-xs")}>
          Full API documentation
          <ArrowUpRight className="h-3.5 w-3.5" />
        </Link>
      </header>

      <div className="grid grid-cols-1 gap-px border-b border-border bg-border md:grid-cols-2">
        <div className="bg-card p-4">
          <div className="text-xs text-muted-foreground">Base URL</div>
          <div className="mt-1.5 flex items-center justify-between gap-2 rounded-md border border-border bg-background px-2.5 py-1">
            <code className="truncate font-mono text-xs">{BASE}/v1</code>
            <CopyButton text={`${BASE}/v1`} label="Copy base URL" />
          </div>
        </div>
        <div className="bg-card p-4">
          <div className="text-xs text-muted-foreground">Send your key in every request</div>
          <div className="mt-1.5 flex items-center justify-between gap-2 rounded-md border border-border bg-background px-2.5 py-1">
            <code className="truncate font-mono text-xs">X-API-Key: $RELAYAI_API_KEY</code>
            <CopyButton text="RELAYAI_API_KEY=" label="Copy variable name" />
          </div>
          <p className="mt-1 flex gap-1 text-[11px] text-[var(--tone-warning)]">
            <ShieldAlert className="mt-px h-3 w-3 shrink-0" />
            Backend only. Never put a key in browser JavaScript, mobile apps or a public repository.
          </p>
        </div>
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-[240px_1fr]">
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
                      onClick={() => setEndpointId(e.id)}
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
          <div className="flex min-w-0 items-center gap-2 rounded-md border border-border bg-background px-2.5 py-1.5 font-mono text-xs">
            <span className={cn("font-semibold", METHOD_CLS[endpoint.method])}>
              {endpoint.method}
            </span>
            <span className="truncate">{endpoint.path}</span>
          </div>

          {endpoint.body && (
            <label className="block space-y-1">
              <span className="flex items-center justify-between font-mono text-[11px] text-muted-foreground">
                JSON body
                <button
                  type="button"
                  onClick={() => setBody(defaultBody)}
                  className="font-sans hover:text-foreground"
                >
                  Reset
                </button>
              </span>
              <textarea
                value={body}
                onChange={(e) => setBody(e.target.value)}
                rows={Math.min(12, body.split("\n").length + 1)}
                spellCheck={false}
                aria-invalid={!!parsed.error}
                className={cn(
                  "w-full resize-y rounded-md border border-input bg-background px-2.5 py-1.5 font-mono text-xs leading-relaxed outline-none focus-visible:border-ring focus-visible:ring-1 focus-visible:ring-ring",
                  parsed.error && "border-destructive",
                )}
              />
              {parsed.error && <span className="text-[11px] text-destructive">{parsed.error}</span>}
            </label>
          )}

          <div
            role="tablist"
            aria-label="Language"
            className="inline-flex flex-wrap rounded-md border border-border p-0.5"
          >
            {LANGUAGES.map((l) => (
              <button
                key={l}
                type="button"
                role="tab"
                aria-selected={lang === l}
                onClick={() => setLang(l)}
                className={cn(
                  "rounded px-2 py-0.5 text-xs",
                  lang === l
                    ? "bg-accent font-medium text-foreground"
                    : "text-muted-foreground hover:text-foreground",
                )}
              >
                {l}
              </button>
            ))}
          </div>
          <div className="relative rounded-md border border-border bg-background">
            <div className="absolute right-1.5 top-1.5">
              <CopyButton text={code} label="Copy code" />
            </div>
            <pre className="overflow-auto p-3 pr-20 font-mono text-xs leading-relaxed">
              <code>{code}</code>
            </pre>
          </div>

          <Link to="/docs/api-reference" hash={endpoint.id} className={cn(linkCls, "text-[11px]")}>
            Parameters, response and errors for {endpoint.label.toLowerCase()}
            <ArrowUpRight className="h-3 w-3" />
          </Link>
        </div>
      </div>
    </section>
  );
}
