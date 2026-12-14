import { createFileRoute } from "@tanstack/react-router";
import { CodeBlock } from "@/dashboards/public/components/CodeBlock";

export const Route = createFileRoute("/_public/docs/authentication")({
  head: () => ({
    meta: [
      { title: "Authentication — RelayAI Docs" },
      {
        name: "description",
        content:
          "Authenticate backend requests with X-API-Key: environments, scopes, expiry, rotation and secure storage.",
      },
    ],
  }),
  component: AuthenticationDocsPage,
});

const code = "font-mono text-xs";
const p = "text-sm leading-relaxed text-[#696969]";
const h2 = "text-xl font-semibold text-[#191919]";
const th = "px-4 py-2.5 font-medium";
const td = "px-4 py-3 text-sm text-[#696969]";

function AuthenticationDocsPage() {
  return (
    <div className="space-y-8">
      <header className="space-y-3 border-b border-[#E6E3DD] pb-6">
        <div className="font-mono text-xs font-medium uppercase tracking-wider text-[#9C3D32]">
          Guides
        </div>
        <h1 className="text-3xl font-semibold tracking-tight text-[#191919]">Authentication</h1>
        <p className="text-base leading-relaxed text-[#696969]">
          Your backend calls <code className={code}>/v1/*</code> with an API key that belongs to
          your company, not to the employee who created it. Admins and developers create, rotate and
          revoke keys under <strong>API keys</strong> in the portal.
        </p>
      </header>

      <section id="api-key-header" className="space-y-3">
        <h2 className={h2}>Sending the key</h2>
        <p className={p}>
          Send the key in the <code className={code}>X-API-Key</code> header on every request. Keys
          in query strings are never accepted. A missing, unknown, expired or revoked key gets{" "}
          <code className={code}>401</code>; a valid key without the needed scope gets{" "}
          <code className={code}>403</code>.
        </p>
        <CodeBlock
          title="HTTP"
          language="http"
          code={`POST /v1/tickets HTTP/1.1
Host: api.relayai.io
Content-Type: application/json
X-API-Key: relayai_live_a1b2c3d4_your_secret_value`}
        />
      </section>

      <section id="environments" className="space-y-3">
        <h2 className={h2}>Test and production keys</h2>
        <p className={p}>
          Both kinds of key use the same base URL, but they see separate data. A test key only reads
          and creates test tickets and only searches test knowledge; a production key never sees
          test data. Use test keys while you build and in CI.
        </p>
        <div className="overflow-x-auto rounded-lg border border-[#E6E3DD] bg-white">
          <table className="w-full text-left text-sm">
            <thead className="border-b border-[#E6E3DD] bg-[#F7F6F2] text-xs uppercase tracking-wider text-[#696969]">
              <tr>
                <th className={th}>Environment</th>
                <th className={th}>Key starts with</th>
                <th className={th}>Default lifetime</th>
                <th className={th}>Maximum lifetime</th>
                <th className={th}>Active keys per company</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-[#E6E3DD] text-[#191919]">
              <tr>
                <td className={td}>Test</td>
                <td className={td}>
                  <code className={code}>relayai_test_</code>
                </td>
                <td className={td}>30 days</td>
                <td className={td}>90 days</td>
                <td className={td}>10</td>
              </tr>
              <tr>
                <td className={td}>Production</td>
                <td className={td}>
                  <code className={code}>relayai_live_</code>
                </td>
                <td className={td}>90 days</td>
                <td className={td}>365 days</td>
                <td className={td}>10</td>
              </tr>
            </tbody>
          </table>
        </div>
        <p className={p}>
          Every key expires. Create a replacement before the expiry date shown in the portal;
          expired keys are rejected and cannot be extended.
        </p>
      </section>

      <section id="scopes" className="space-y-3">
        <h2 className={h2}>Scopes</h2>
        <p className={p}>
          Pick the smallest set of scopes your integration needs. There is no default: a key without
          a scope cannot call anything.
        </p>
        <div className="overflow-x-auto rounded-lg border border-[#E6E3DD] bg-white">
          <table className="w-full text-left text-sm">
            <thead className="border-b border-[#E6E3DD] bg-[#F7F6F2] text-xs uppercase tracking-wider text-[#696969]">
              <tr>
                <th className={th}>Scope</th>
                <th className={th}>Allows</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-[#E6E3DD] text-[#191919]">
              <tr>
                <td className="px-4 py-3 font-mono text-xs">tickets:write</td>
                <td className={td}>
                  <code className={code}>POST /v1/tickets</code>
                </td>
              </tr>
              <tr>
                <td className="px-4 py-3 font-mono text-xs">tickets:read</td>
                <td className={td}>
                  <code className={code}>GET /v1/tickets/{"{ticket_id}"}</code>
                </td>
              </tr>
              <tr>
                <td className="px-4 py-3 font-mono text-xs">customers:read</td>
                <td className={td}>
                  <code className={code}>GET /v1/customers</code>,{" "}
                  <code className={code}>GET /v1/customers/{"{customer_id}"}</code>
                </td>
              </tr>
              <tr>
                <td className="px-4 py-3 font-mono text-xs">customers:write</td>
                <td className={td}>
                  <code className={code}>POST /v1/customers</code>,{" "}
                  <code className={code}>PATCH /v1/customers/{"{customer_id}"}</code>
                </td>
              </tr>
              <tr>
                <td className="px-4 py-3 font-mono text-xs">knowledge:read</td>
                <td className={td}>
                  <code className={code}>GET /v1/knowledge/documents</code>,{" "}
                  <code className={code}>POST /v1/knowledge/search</code>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        <p className={p}>
          <code className={code}>knowledge:write</code>, <code className={code}>webhooks:read</code>
          , <code className={code}>webhooks:write</code> and{" "}
          <code className={code}>usage:read</code> are reserved for upcoming endpoints and cannot be
          granted yet. Keys created before the customer endpoints existed do not carry{" "}
          <code className={code}>customers:*</code>; rotate or create a key to add them.
        </p>
      </section>

      <section id="storing-keys" className="space-y-3">
        <h2 className={h2}>Storing your key</h2>
        <p className={p}>
          The full key is shown once, when it is created or rotated. Copy it straight into your
          backend&apos;s environment; RelayAI only keeps a hash and cannot show it again.
        </p>
        <CodeBlock
          title=".env (backend only)"
          language="bash"
          code={`# Production
RELAYAI_API_KEY=relayai_live_xxxxxxxxxxxxx
RELAYAI_BASE_URL=https://api.relayai.io/v1

# or, for development / CI
# RELAYAI_API_KEY=relayai_test_xxxxxxxxxxxxx`}
        />
        <CodeBlock
          title=".gitignore"
          language="bash"
          code={`.env
.env.*
!.env.example`}
        />
        <ul className="list-disc space-y-1 pl-5 text-sm leading-relaxed text-[#696969]">
          <li>
            Keep <code className={code}>.env</code> out of version control; commit a{" "}
            <code className={code}>.env.example</code> with placeholder values instead.
          </li>
          <li>
            In deployments, use your platform&apos;s secret store (for example AWS Secrets Manager,
            GCP Secret Manager, Vault, Kubernetes secrets, or the environment-secret settings of
            your host) rather than files.
          </li>
          <li>
            Never put a key in frontend JavaScript, a mobile app bundle, a public repository, a URL,
            or logs. Browsers and apps should call your backend, and your backend calls RelayAI.
          </li>
          <li>
            Use separate keys per service and per environment so one can be rotated without touching
            the others.
          </li>
        </ul>
      </section>

      <section id="examples" className="space-y-3">
        <h2 className={h2}>Backend examples</h2>
        <CodeBlock
          title="Python — FastAPI"
          language="python"
          code={`import os
import httpx
from fastapi import FastAPI

RELAYAI_API_KEY = os.environ["RELAYAI_API_KEY"]        # fail fast if missing
RELAYAI_BASE_URL = os.environ.get("RELAYAI_BASE_URL", "https://api.relayai.io/v1")

relayai = httpx.AsyncClient(
    base_url=RELAYAI_BASE_URL,
    headers={"X-API-Key": RELAYAI_API_KEY},
    timeout=10.0,
)
app = FastAPI()

@app.post("/support/tickets")
async def open_ticket(title: str, message: str):
    resp = await relayai.post("/tickets", json={"title": title, "message": message})
    resp.raise_for_status()
    return resp.json()`}
        />
        <CodeBlock
          title="JavaScript — Node.js (18+)"
          language="javascript"
          code={`const RELAYAI_API_KEY = process.env.RELAYAI_API_KEY;
const RELAYAI_BASE_URL = process.env.RELAYAI_BASE_URL ?? "https://api.relayai.io/v1";
if (!RELAYAI_API_KEY) throw new Error("RELAYAI_API_KEY is not set");

export async function openTicket(title, message) {
  const res = await fetch(\`\${RELAYAI_BASE_URL}/tickets\`, {
    method: "POST",
    headers: { "X-API-Key": RELAYAI_API_KEY, "Content-Type": "application/json" },
    body: JSON.stringify({ title, message }),
  });
  if (!res.ok) throw new Error(\`RelayAI error \${res.status}\`);
  return res.json();
}`}
        />
      </section>

      <section id="rotation-revocation" className="space-y-3">
        <h2 className={h2}>Rotating a key</h2>
        <p className={p}>
          Rotation issues a new secret with the same name, scopes and environment, and a fresh
          expiry.
        </p>
        <ol className="list-decimal space-y-1 pl-5 text-sm leading-relaxed text-[#696969]">
          <li>
            Click <strong>Rotate</strong> on the key (or call{" "}
            <code className={code}>POST /api-keys/{"{key_id}"}/rotate</code>) and copy the new
            secret.
          </li>
          <li>
            Update <code className={code}>RELAYAI_API_KEY</code> in your secret store and redeploy
            or restart your service.
          </li>
          <li>
            Production keys: the old key keeps working for up to 24 hours (never past its own
            expiry), so you can deploy without downtime. Test keys: the old key stops working
            immediately.
          </li>
        </ol>
      </section>

      <section id="leaked-key" className="space-y-3">
        <h2 className={h2}>If a key leaks</h2>
        <p className={p}>
          Revoke it at once with <strong>Revoke</strong> in the portal (or{" "}
          <code className={code}>DELETE /api-keys/{"{key_id}"}</code>). Revocation takes effect on
          the next request, including for a key that is still in its rotation grace period. Then
          create a new key, update your secret store, remove the secret from wherever it leaked (for
          example rewrite git history), and review the key&apos;s usage in the portal for unexpected
          requests.
        </p>
      </section>

      <section id="rate-limits" className="space-y-3">
        <h2 className={h2}>Rate limits</h2>
        <p className={p}>
          Your plan sets a per-minute request limit for the whole company; all keys share it, so
          adding keys does not add capacity. Each key also has its own per-minute limit (lower for
          test keys) so one integration cannot use up the company&apos;s allowance. Over the limit
          you get <code className={code}>429</code> with <code className={code}>Retry-After</code>{" "}
          and <code className={code}>X-RateLimit-Scope</code> (<code className={code}>key</code> or{" "}
          <code className={code}>organization</code>). Successful responses carry{" "}
          <code className={code}>X-RateLimit-Limit</code> and{" "}
          <code className={code}>X-RateLimit-Remaining</code>.
        </p>
      </section>

      <section id="user-vs-machine-auth" className="space-y-3">
        <h2 className={h2}>Machine keys vs. user sessions</h2>
        <p className={p}>
          People sign in to the portal and get short-lived session tokens for managing settings,
          keys and knowledge. Those tokens are not accepted on <code className={code}>/v1</code>;
          server-to-server integrations always use <code className={code}>X-API-Key</code>.
        </p>
      </section>
    </div>
  );
}
