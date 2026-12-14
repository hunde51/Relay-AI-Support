import { createFileRoute, Link } from "@tanstack/react-router";
import { CodeBlock } from "@/dashboards/public/components/CodeBlock";

export const Route = createFileRoute("/_public/docs/quickstart")({
  head: () => ({
    meta: [
      { title: "Quickstart — RelayAI Docs" },
      {
        name: "description",
        content:
          "Create an account, issue an API key, and send your first POST /v1/tickets request.",
      },
    ],
  }),
  component: QuickstartPage,
});

function QuickstartPage() {
  return (
    <div className="space-y-8">
      <header className="space-y-3 border-b border-[#E6E3DD] pb-6">
        <div className="font-mono text-xs font-medium uppercase tracking-wider text-[#9C3D32]">
          Guides
        </div>
        <h1 className="text-3xl font-semibold tracking-tight text-[#191919]">Quickstart</h1>
        <p className="text-base leading-relaxed text-[#696969]">
          Create an organization, generate an API key, and send your first authenticated backend
          request to RelayAI.
        </p>
      </header>

      <section id="create-account" className="space-y-3">
        <h2 className="text-xl font-semibold text-[#191919]">1. Create an organization</h2>
        <p className="text-sm leading-relaxed text-[#696969]">
          Sign up on{" "}
          <Link to="/signup" className="font-medium text-[#9C3D32] hover:underline">
            /signup
          </Link>{" "}
          to register your company and create the initial{" "}
          <code className="font-mono text-xs">admin</code> user, or send a signup request directly:
        </p>
        <CodeBlock
          title="cURL — POST /organizations"
          language="bash"
          code={`curl -X POST http://localhost:8000/organizations \\
  -H "Content-Type: application/json" \\
  -d '{
    "org_name": "Acme Corp",
    "admin_email": "dev@acme.com",
    "admin_name": "Alex Rivera",
    "password": "ChooseAStrongPassword1!"
  }'`}
        />
      </section>

      <section id="create-api-key" className="space-y-3">
        <h2 className="text-xl font-semibold text-[#191919]">2. Generate an API key</h2>
        <p className="text-sm leading-relaxed text-[#696969]">
          Using the bearer token returned by login or signup (or inside Workspace Settings after
          signing in), create a company API key. Choose the scopes explicitly (there is no
          default grant) and an environment: <code className="font-mono text-xs">test</code> keys
          (<code className="font-mono text-xs">relayai_test_…</code>) only see test data,{" "}
          <code className="font-mono text-xs">production</code> keys
          (<code className="font-mono text-xs">relayai_live_…</code>) only see production data. The
          secret is shown only once in the response.
        </p>
        <CodeBlock
          title="cURL — POST /api-keys"
          language="bash"
          code={`curl -X POST http://localhost:8000/api-keys \\
  -H "Authorization: Bearer <ACCESS_TOKEN>" \\
  -H "Content-Type: application/json" \\
  -d '{"name": "Production Backend", "environment": "production", "scopes": ["tickets:read", "tickets:write"]}'`}
        />
        <div
          role="note"
          className="rounded-lg border border-[#9C3D32]/30 bg-[#9C3D32]/[0.04] p-4 text-xs leading-relaxed text-[#191919]"
        >
          <strong>Keep secrets on your backend:</strong> Store the returned{" "}
          <code className="font-mono">relayai_live_…</code> / <code className="font-mono">relayai_test_…</code> secret in server environment variables or a
          secret manager. Never embed API keys in browser JavaScript or public mobile apps.
        </div>
      </section>

      <section id="send-first-request" className="space-y-3">
        <h2 className="text-xl font-semibold text-[#191919]">3. Create a ticket via API</h2>
        <p className="text-sm leading-relaxed text-[#696969]">
          Send a POST request from your backend to{" "}
          <code className="font-mono text-xs">/v1/tickets</code> with the{" "}
          <code className="font-mono text-xs">X-API-Key</code> header:
        </p>
        <CodeBlock
          title="Python — POST /v1/tickets"
          language="python"
          code={`import os
import httpx

resp = httpx.post(
    "http://localhost:8000/v1/tickets",
    headers={"X-API-Key": os.environ["RELAYAI_API_KEY"]},
    json={
        "title": "Webhook retries failing on 502",
        "message": "Our billing service returned 502 during deploy.",
        "priority": "medium",
        "category": "technical",
    },
)
resp.raise_for_status()
print(resp.json())`}
        />
      </section>

      <section id="retrieve-ticket" className="space-y-3">
        <h2 className="text-xl font-semibold text-[#191919]">4. Retrieve ticket status</h2>
        <p className="text-sm leading-relaxed text-[#696969]">
          Fetch the persisted ticket by ID using a key with the{" "}
          <code className="font-mono text-xs">tickets:read</code> scope:
        </p>
        <CodeBlock
          title="cURL — GET /v1/tickets/{ticket_id}"
          language="bash"
          code={`curl http://localhost:8000/v1/tickets/TKT-A1B2C3 \\
  -H "X-API-Key: $RELAYAI_API_KEY"`}
        />
      </section>
    </div>
  );
}
