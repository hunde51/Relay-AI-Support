import { createFileRoute, Link } from "@tanstack/react-router";
import { CodeBlock } from "@/dashboards/public/components/CodeBlock";
import { ERRORS, ERROR_EXAMPLE } from "@/lib/apiReference";

// Generated from the same catalogue as the API reference (src/lib/apiReference.ts).

export const Route = createFileRoute("/_public/docs/errors")({
  head: () => ({
    meta: [
      { title: "Errors — RelayAI Docs" },
      {
        name: "description",
        content:
          "The error object every RelayAI /v1 error returns, each status and error code, and what to do about it.",
      },
    ],
  }),
  component: ErrorsDocsPage,
});

const h2 = "text-xl font-semibold text-ink";
const p = "text-sm leading-relaxed text-ink-muted";

function Code({ children }: { children: React.ReactNode }) {
  return <code className="font-mono text-xs">{children}</code>;
}

function ErrorsDocsPage() {
  return (
    <div className="space-y-8">
      <header className="space-y-3 border-b border-line pb-6">
        <div className="font-mono text-xs font-medium uppercase tracking-wider text-brand">
          Reference
        </div>
        <h1 className="text-3xl font-semibold tracking-tight text-ink">Errors</h1>
        <p className="text-base leading-relaxed text-ink-muted">
          Every <Code>/v1</Code> error uses a standard HTTP status and the same JSON error object,
          so one handler in your code covers them all.
        </p>
      </header>

      <section id="error-object" className="scroll-mt-28 space-y-3">
        <h2 className={h2}>The error object</h2>
        <CodeBlock
          title="403 from POST /v1/tickets with a key that lacks tickets:write"
          language="json"
          code={JSON.stringify(ERROR_EXAMPLE, null, 2)}
        />
        <ul className="list-disc space-y-1.5 pl-5 text-sm text-ink-muted">
          <li>
            <Code>error.code</Code>: stable and machine-readable. Branch on it in your code.
          </li>
          <li>
            <Code>error.message</Code>: a readable sentence for logs; it may change wording.
          </li>
          <li>
            <Code>error.status</Code>: the HTTP status again.
          </li>
          <li>
            <Code>error.request_id</Code>: the same as the <Code>X-Request-Id</Code> header. Quote
            it when you contact support.
          </li>
          <li>
            Extra fields when they apply: <Code>field_errors</Code> (422, one message per invalid
            field), <Code>scope</Code> (403, the scope the key needs) and <Code>retry_after</Code>{" "}
            (429, seconds to wait).
          </li>
          <li>
            <Code>detail</Code> is kept for older clients; read <Code>error</Code> instead.
          </li>
        </ul>
      </section>

      <section id="status-codes" className="scroll-mt-28 space-y-3">
        <h2 className={h2}>Status codes and error codes</h2>
        <p className={p}>
          Successful calls answer <Code>200</Code> or <Code>201</Code>. Each endpoint in the{" "}
          <Link to="/docs/api-reference" className="text-brand hover:underline">
            API reference
          </Link>{" "}
          lists the errors it can return.
        </p>
        <div className="overflow-x-auto rounded-lg border border-line bg-raised">
          <table className="w-full min-w-[640px] text-left text-xs sm:text-sm">
            <thead className="border-b border-line bg-page text-xs uppercase tracking-wider text-ink-muted">
              <tr>
                <th className="px-4 py-2.5 font-medium">Status</th>
                <th className="px-4 py-2.5 font-medium">Meaning</th>
                <th className="px-4 py-2.5 font-medium">error.code</th>
                <th className="px-4 py-2.5 font-medium">What to do</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-line text-ink-muted">
              {ERRORS.map((e) => (
                <tr key={e.status} id={`status-${e.status}`} className="scroll-mt-28 align-top">
                  <td className="px-4 py-2.5 font-mono text-xs font-semibold text-ink">
                    {e.status}
                  </td>
                  <td className="px-4 py-2.5">{e.meaning}</td>
                  <td className="px-4 py-2.5 font-mono text-xs">{e.codes}</td>
                  <td className="px-4 py-2.5">{e.action}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>

      <section id="retry-guidance" className="scroll-mt-28 space-y-3">
        <h2 className={h2}>Which errors to retry</h2>
        <ul className="list-disc space-y-1.5 pl-5 text-sm text-ink-muted">
          <li>
            <Code>429</Code>: wait <Code>Retry-After</Code> seconds, then retry.
          </li>
          <li>
            <Code>503</Code>, <Code>500</Code> and network errors: retry with backoff (1 s, 2 s, 4
            s). When retrying a ticket or a message, send the same <Code>Idempotency-Key</Code> so
            it is never created twice.
          </li>
          <li>
            <Code>401</Code>, <Code>402</Code>, <Code>403</Code>, <Code>404</Code>, <Code>409</Code>{" "}
            and <Code>422</Code>: don&apos;t retry unchanged. Fix the key, the plan or the request
            first.
          </li>
        </ul>
      </section>
    </div>
  );
}
