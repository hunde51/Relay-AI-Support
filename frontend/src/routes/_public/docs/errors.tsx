import { createFileRoute } from "@tanstack/react-router";
import { CodeBlock } from "@/dashboards/public/components/CodeBlock";

export const Route = createFileRoute("/_public/docs/errors")({
  head: () => ({
    meta: [
      { title: "Errors — RelayAI Docs" },
      {
        name: "description",
        content: "HTTP status codes and error payload formats returned by RelayAI.",
      },
    ],
  }),
  component: ErrorsDocsPage,
});

function ErrorsDocsPage() {
  return (
    <div className="space-y-8">
      <header className="space-y-3 border-b border-line pb-6">
        <div className="font-mono text-xs font-medium uppercase tracking-wider text-brand">
          Reference
        </div>
        <h1 className="text-3xl font-semibold tracking-tight text-ink">Errors</h1>
        <p className="text-base leading-relaxed text-ink-muted">
          RelayAI uses standard HTTP status codes alongside FastAPI JSON error responses.
        </p>
      </header>

      <section id="error-formats" className="space-y-3">
        <h2 className="text-xl font-semibold text-ink">Error payload shapes</h2>
        <p className="text-sm leading-relaxed text-ink-muted">
          Authentication, permission, and resource errors return a{" "}
          <code className="font-mono text-xs">detail</code> string. Request validation errors (422)
          return FastAPI&apos;s structured validation list. Plan limit rejections (402) return a
          structured <code className="font-mono text-xs">detail</code> object.
        </p>
        <CodeBlock
          title="Example Error Payloads"
          language="json"
          code={`// 401 Unauthorized / 403 Forbidden / 404 Not Found
{
  "detail": "tickets:write scope required"
}

// 422 Unprocessable Entity
{
  "detail": [
    {
      "loc": ["body", "priority"],
      "msg": "Input should be 'low', 'medium', 'high' or 'critical'",
      "type": "enum"
    }
  ]
}`}
        />
      </section>

      <section id="status-codes" className="space-y-3">
        <h2 className="text-xl font-semibold text-ink">HTTP status codes</h2>
        <div className="overflow-x-auto rounded-lg border border-line bg-raised">
          <table className="w-full text-left text-sm">
            <thead className="border-b border-line bg-page text-xs uppercase tracking-wider text-ink-muted">
              <tr>
                <th className="px-4 py-2.5 font-medium">Status</th>
                <th className="px-4 py-2.5 font-medium">Meaning</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-line text-ink-muted">
              <tr>
                <td className="px-4 py-2.5 font-mono text-xs text-ink">200 / 201</td>
                <td className="px-4 py-2.5">Request succeeded / ticket created.</td>
              </tr>
              <tr>
                <td className="px-4 py-2.5 font-mono text-xs text-ink">401</td>
                <td className="px-4 py-2.5">
                  Missing, invalid, expired, or revoked{" "}
                  <code className="font-mono text-xs">X-API-Key</code> or bearer token.
                </td>
              </tr>
              <tr>
                <td className="px-4 py-2.5 font-mono text-xs text-ink">402</td>
                <td className="px-4 py-2.5">
                  Organization reached its monthly ticket or knowledge document plan limit.
                </td>
              </tr>
              <tr>
                <td className="px-4 py-2.5 font-mono text-xs text-ink">403</td>
                <td className="px-4 py-2.5">
                  API key lacks required scope or attempted cross-organization access.
                </td>
              </tr>
              <tr>
                <td className="px-4 py-2.5 font-mono text-xs text-ink">404</td>
                <td className="px-4 py-2.5">Requested ticket or resource does not exist.</td>
              </tr>
              <tr>
                <td className="px-4 py-2.5 font-mono text-xs text-ink">422</td>
                <td className="px-4 py-2.5">Request body failed Pydantic schema validation.</td>
              </tr>
              <tr>
                <td className="px-4 py-2.5 font-mono text-xs text-ink">429</td>
                <td className="px-4 py-2.5">
                  Per-organization rate limit exceeded (
                  <code className="font-mono text-xs">rate_limit_exceeded</code>).
                </td>
              </tr>
              <tr>
                <td className="px-4 py-2.5 font-mono text-xs text-ink">500 / 503</td>
                <td className="px-4 py-2.5">
                  Server error or unconfigured external dependency (e.g. SMTP not configured on
                  reset).
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>

      <section id="plan-limits" className="space-y-3">
        <h2 className="text-xl font-semibold text-ink">Plan limit responses (402)</h2>
        <CodeBlock
          title="402 Payment Required — ticket_limit_exceeded"
          language="json"
          code={`{
  "detail": {
    "code": "ticket_limit_exceeded",
    "message": "Your organization has reached its monthly ticket limit (500). Upgrade your plan to create more tickets.",
    "current": 500,
    "limit": 500,
    "plan": "starter"
  }
}`}
        />
      </section>

      <section id="retry-guidance" className="space-y-3">
        <h2 className="text-xl font-semibold text-ink">Handling retries safely</h2>
        <p className="text-sm leading-relaxed text-ink-muted">
          Do not automatically retry <code className="font-mono text-xs">401</code>,{" "}
          <code className="font-mono text-xs">402</code>,{" "}
          <code className="font-mono text-xs">403</code>, or{" "}
          <code className="font-mono text-xs">422</code> responses without fixing credentials,
          quotas, or payloads. For transient <code className="font-mono text-xs">429</code> or{" "}
          <code className="font-mono text-xs">5xx</code> errors, apply exponential backoff.
        </p>
      </section>
    </div>
  );
}
