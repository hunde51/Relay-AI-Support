import { useState } from "react";
import { createFileRoute, Link } from "@tanstack/react-router";
import { CodeBlock } from "@/dashboards/public/components/CodeBlock";
import { API_BASE_URL } from "@/lib/api/client";
import { cn } from "@/lib/utils";
import {
  ENDPOINTS,
  GROUPS,
  KEY_RATE_LIMITS,
  LANGUAGES,
  exampleUrl,
  snippet,
  type Endpoint,
  type Language,
} from "@/lib/apiReference";

// Generated from the same catalogue as the portal's code examples (src/lib/apiReference.ts),
// whose examples `npm run verify:api-docs` runs against the real API.

export const Route = createFileRoute("/_public/docs/api-reference")({
  head: () => ({
    meta: [
      { title: "API Reference — RelayAI Docs" },
      {
        name: "description",
        content:
          "Every RelayAI /v1 endpoint: parameters, request bodies, code in five languages, example responses, errors, limits and retries.",
      },
    ],
  }),
  component: ApiReferencePage,
});

const BASE = API_BASE_URL.replace(/\/$/, "");

const CODE_LANGUAGE: Partial<Record<Language, "bash" | "javascript" | "python">> = {
  cURL: "bash",
  "Node.js": "javascript",
  Python: "python",
};

const METHOD_CLS: Record<Endpoint["method"], string> = {
  GET: "bg-brand/10 text-brand",
  POST: "bg-ok/15 text-ok",
  PATCH: "bg-page-alt text-ink",
};

const h2 = "text-xl font-semibold text-ink";
const p = "text-sm leading-relaxed text-ink-muted";

function Code({ children }: { children: React.ReactNode }) {
  return <code className="font-mono text-xs">{children}</code>;
}

function ParamTable({ e }: { e: Endpoint }) {
  return (
    <div className="overflow-x-auto rounded-lg border border-line bg-raised">
      <table className="w-full text-left text-xs sm:text-sm">
        <thead className="border-b border-line bg-page text-xs uppercase tracking-wider text-ink-muted">
          <tr>
            <th className="px-4 py-2.5 font-medium">Parameter</th>
            <th className="px-4 py-2.5 font-medium">In</th>
            <th className="px-4 py-2.5 font-medium">Type</th>
            <th className="px-4 py-2.5 font-medium">Description</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-line text-ink-muted">
          {e.params.map((x) => (
            <tr key={`${x.in}-${x.name}`} className="align-top">
              <td className="whitespace-nowrap px-4 py-2.5 font-mono text-xs text-ink">
                {x.name}
                {x.required && (
                  <span className="text-danger" title="Required">
                    {" "}
                    *
                  </span>
                )}
              </td>
              <td className="px-4 py-2.5">{x.in}</td>
              <td className="px-4 py-2.5 font-mono text-xs">{x.type}</td>
              <td className="px-4 py-2.5">{x.description}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function EndpointSection({ e, lang }: { e: Endpoint; lang: Language }) {
  const errors = ["401", "403", ...e.errors, "429"].sort();
  return (
    <section id={e.id} className="scroll-mt-28 space-y-4 border-t border-line pt-6">
      <div className="flex flex-wrap items-center gap-2.5">
        <span
          className={cn(
            "rounded px-2.5 py-0.5 font-mono text-xs font-semibold",
            METHOD_CLS[e.method],
          )}
        >
          {e.method}
        </span>
        <h3 className="font-mono text-lg font-semibold text-ink">{e.path}</h3>
      </div>
      <p className="text-sm font-medium text-ink">{e.label}</p>
      <p className={p}>{e.summary}</p>
      <ul className="flex flex-wrap gap-x-5 gap-y-1 text-xs text-ink-muted">
        <li>
          Scope: <Code>{e.scope}</Code>
        </li>
        <li>
          Success: <Code>{e.success}</Code>
        </li>
        {e.idempotent && (
          <li>
            <a href="#idempotency" className="text-brand hover:underline">
              Idempotent
            </a>
          </li>
        )}
        {e.paginated && (
          <li>
            <a href="#pagination" className="text-brand hover:underline">
              Paginated
            </a>
          </li>
        )}
      </ul>

      {e.params.length > 0 && <ParamTable e={e} />}

      {e.body && (
        <CodeBlock title="Request body" language="json" code={JSON.stringify(e.body, null, 2)} />
      )}
      <CodeBlock
        title={`Example · ${lang}`}
        language={CODE_LANGUAGE[lang]}
        code={snippet(e, lang, exampleUrl(BASE, e), e.body)}
      />
      <CodeBlock
        title={`Example response · ${e.success}`}
        language="json"
        code={JSON.stringify(e.example, null, 2)}
      />
      <p className="text-xs text-ink-muted">
        Errors:{" "}
        {errors.map((c, i) => (
          <span key={c}>
            {i > 0 && " · "}
            <Link to="/docs/errors" hash={`status-${c}`} className="font-mono hover:text-brand">
              {c}
            </Link>
          </span>
        ))}
      </p>
    </section>
  );
}

function ApiReferencePage() {
  const [lang, setLang] = useState<Language>("cURL");
  const paginated = ENDPOINTS.filter((e) => e.paginated);
  const idempotent = ENDPOINTS.filter((e) => e.idempotent);

  return (
    <div className="space-y-8">
      <header className="space-y-3 border-b border-line pb-6">
        <div className="font-mono text-xs font-medium uppercase tracking-wider text-brand">
          Reference
        </div>
        <h1 className="text-3xl font-semibold tracking-tight text-ink">API Reference</h1>
        <p className="text-base leading-relaxed text-ink-muted">
          Every endpoint of RelayAI&apos;s <Code>/v1</Code> API: what it does, its parameters, a
          request in five languages, a real example response and the errors it can return. Call it
          from your backend with a key from the portal&apos;s API Keys page.
        </p>
      </header>

      <section id="base-url" className="scroll-mt-28 space-y-3">
        <h2 className={h2}>Base URL and authentication</h2>
        <CodeBlock title="Base URL" code={`${BASE}/v1`} />
        <ul className="list-disc space-y-1.5 pl-5 text-sm text-ink-muted">
          <li>
            Send your key in every request as <Code>X-API-Key</Code>. Keep it on your server in{" "}
            <Code>RELAYAI_API_KEY</Code>; never in browser JavaScript, mobile apps or a public
            repository.
          </li>
          <li>
            Test keys (<Code>relayai_test_…</Code>) see only test data. Live keys (
            <Code>relayai_live_…</Code>) see only live data and count toward your monthly quota.
          </li>
          <li>
            Each key has scopes; every endpoint below names the one it needs. See{" "}
            <Link to="/docs/authentication" hash="scopes" className="text-brand hover:underline">
              Authentication
            </Link>
            .
          </li>
          <li>
            Send JSON bodies with <Code>Content-Type: application/json</Code>. Times are UTC.
          </li>
        </ul>
      </section>

      <div className="sticky top-16 z-10 -mx-2 bg-page px-2 py-2">
        <div className="flex flex-wrap items-center gap-2 rounded-lg border border-line bg-raised px-3 py-2">
          <span className="text-xs text-ink-muted">Examples in</span>
          <div role="tablist" aria-label="Language" className="inline-flex flex-wrap gap-1">
            {LANGUAGES.map((l) => (
              <button
                key={l}
                type="button"
                role="tab"
                aria-selected={lang === l}
                onClick={() => setLang(l)}
                className={cn(
                  "rounded px-2.5 py-1 text-xs",
                  lang === l ? "bg-page font-medium text-ink" : "text-ink-muted hover:text-ink",
                )}
              >
                {l}
              </button>
            ))}
          </div>
        </div>
      </div>

      {GROUPS.map((g) => (
        <section key={g} id={`group-${g.toLowerCase()}`} className="space-y-6">
          <h2 className={h2}>{g}</h2>
          {ENDPOINTS.filter((e) => e.group === g).map((e) => (
            <EndpointSection key={e.id} e={e} lang={lang} />
          ))}
        </section>
      ))}

      <section id="idempotency" className="scroll-mt-28 space-y-3 border-t border-line pt-6">
        <h2 className={h2}>Idempotency</h2>
        <p className={p}>
          {idempotent.map((e, i) => (
            <span key={e.id}>
              {i > 0 && " and "}
              <Code>
                {e.method} {e.path}
              </Code>
            </span>
          ))}{" "}
          accept an <Code>Idempotency-Key</Code> header (up to 255 characters; a UUID works). Send a
          new key for each new ticket or message, and the same key when you retry it: within 24
          hours RelayAI returns the first result (<Code>200</Code> with{" "}
          <Code>Idempotent-Replay: true</Code>) instead of creating a duplicate. Reusing a key for a
          different request is refused with <Code>409 idempotency_key_reused</Code>.
        </p>
      </section>

      <section id="pagination" className="scroll-mt-28 space-y-3 border-t border-line pt-6">
        <h2 className={h2}>Pagination</h2>
        <p className={p}>
          {paginated.map((e) => e.label).join(" and ")} take <Code>page</Code> (from 1) and{" "}
          <Code>page_size</Code> (1–100, default 25), and return <Code>items</Code>,{" "}
          <Code>total</Code>, <Code>page</Code>, <Code>page_size</Code> and <Code>pages</Code>.
          Fetch the next page while <Code>page &lt; pages</Code>.
        </p>
      </section>

      <section id="limits" className="scroll-mt-28 space-y-3 border-t border-line pt-6">
        <h2 className={h2}>Limits</h2>
        <ul className="list-disc space-y-1.5 pl-5 text-sm text-ink-muted">
          <li>
            Per key: <Code>{KEY_RATE_LIMITS.live}</Code> requests a minute for live keys and{" "}
            <Code>{KEY_RATE_LIMITS.test}</Code> for test keys. Your plan can set a lower limit per
            environment.
          </li>
          <li>
            Live keys also have a monthly request quota set by your plan; the portal&apos;s Usage
            page shows how much is left. Test keys have no monthly quota.
          </li>
          <li>
            Responses carry <Code>X-RateLimit-Limit</Code>, <Code>X-RateLimit-Remaining</Code> and{" "}
            <Code>X-Request-Id</Code>. Quote the request id when you contact support.
          </li>
        </ul>
      </section>

      <section id="timeouts-retries" className="scroll-mt-28 space-y-3 border-t border-line pt-6">
        <h2 className={h2}>Timeouts and retries</h2>
        <ul className="list-disc space-y-1.5 pl-5 text-sm text-ink-muted">
          <li>
            <Code>429</Code>: wait <Code>Retry-After</Code> seconds, then retry. <Code>503</Code>{" "}
            and network errors: back off 1 s, 2 s, 4 s.
          </li>
          <li>Other 4xx: fix the request; retrying it unchanged won&apos;t help.</li>
          <li>
            Knowledge search answers in about a second. RelayAI gives the AI provider at most two
            5-second tries, then answers <Code>503</Code>, so keep your client timeout above that
            (the examples use 30 s).
          </li>
          <li>
            Retrying a ticket or a message? Reuse its <Code>Idempotency-Key</Code> to get the first
            one back, never a duplicate.
          </li>
        </ul>
        <p className={p}>
          Every error code and what to do about it:{" "}
          <Link to="/docs/errors" className="text-brand hover:underline">
            Errors
          </Link>
          .
        </p>
      </section>
    </div>
  );
}
