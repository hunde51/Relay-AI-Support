import { createFileRoute } from "@tanstack/react-router";
import { CodeBlock } from "@/dashboards/public/components/CodeBlock";

export const Route = createFileRoute("/_public/docs/api-reference")({
  head: () => ({
    meta: [
      { title: "API Reference — RelayAI Docs" },
      { name: "description", content: "Verified OpenAPI schemas and endpoints for RelayAI /v1." },
    ],
  }),
  component: ApiReferencePage,
});

function ApiReferencePage() {
  return (
    <div className="space-y-8">
      <header className="space-y-3 border-b border-[#E6E3DD] pb-6">
        <div className="font-mono text-xs font-medium uppercase tracking-wider text-[#9C3D32]">
          Reference
        </div>
        <h1 className="text-3xl font-semibold tracking-tight text-[#191919]">API Reference</h1>
        <p className="text-base leading-relaxed text-[#696969]">
          Verified HTTP contracts for RelayAI&apos;s external{" "}
          <code className="font-mono text-xs">/v1</code> API. Interactive OpenAPI docs are also
          served by the backend at <code className="font-mono text-xs">/docs</code>.
        </p>
      </header>

      <section id="base-url" className="space-y-3">
        <h2 className="text-xl font-semibold text-[#191919]">Base URL and headers</h2>
        <p className="text-sm leading-relaxed text-[#696969]">
          Local development runs on <code className="font-mono text-xs">http://localhost:8000</code>
          . All <code className="font-mono text-xs">/v1/*</code> endpoints require{" "}
          <code className="font-mono text-xs">X-API-Key</code> and return JSON.
        </p>
      </section>

      <section id="create-ticket" className="space-y-4">
        <div className="flex flex-wrap items-center gap-2.5">
          <span className="rounded bg-[#23865B]/15 px-2.5 py-0.5 font-mono text-xs font-semibold text-[#23865B]">
            POST
          </span>
          <h2 className="font-mono text-lg font-semibold text-[#191919]">/v1/tickets</h2>
        </div>
        <p className="text-sm leading-relaxed text-[#696969]">
          Creates a support ticket scoped to the API key&apos;s organization. Requires{" "}
          <code className="font-mono text-xs">tickets:write</code> scope. Subject to the
          organization&apos;s monthly ticket limit (returns{" "}
          <code className="font-mono text-xs">402</code> when exceeded).
        </p>

        <div className="overflow-x-auto rounded-lg border border-[#E6E3DD] bg-white">
          <table className="w-full text-left text-xs sm:text-sm">
            <thead className="border-b border-[#E6E3DD] bg-[#F7F6F2] text-xs uppercase tracking-wider text-[#696969]">
              <tr>
                <th className="px-4 py-2.5 font-medium">Field</th>
                <th className="px-4 py-2.5 font-medium">Type</th>
                <th className="px-4 py-2.5 font-medium">Details</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-[#E6E3DD] text-[#191919]">
              <tr>
                <td className="px-4 py-2.5 font-mono text-xs">title</td>
                <td className="px-4 py-2.5 font-mono text-xs text-[#696969]">string (required)</td>
                <td className="px-4 py-2.5 text-[#696969]">
                  Short summary of the support request.
                </td>
              </tr>
              <tr>
                <td className="px-4 py-2.5 font-mono text-xs">message</td>
                <td className="px-4 py-2.5 font-mono text-xs text-[#696969]">string (required)</td>
                <td className="px-4 py-2.5 text-[#696969]">Detailed body of the issue.</td>
              </tr>
              <tr>
                <td className="px-4 py-2.5 font-mono text-xs">priority</td>
                <td className="px-4 py-2.5 font-mono text-xs text-[#696969]">
                  string (default &quot;medium&quot;)
                </td>
                <td className="px-4 py-2.5 text-[#696969]">
                  One of <code className="font-mono text-xs">low</code>,{" "}
                  <code className="font-mono text-xs">medium</code>,{" "}
                  <code className="font-mono text-xs">high</code>,{" "}
                  <code className="font-mono text-xs">critical</code>.
                </td>
              </tr>
              <tr>
                <td className="px-4 py-2.5 font-mono text-xs">category</td>
                <td className="px-4 py-2.5 font-mono text-xs text-[#696969]">
                  string (default &quot;general&quot;)
                </td>
                <td className="px-4 py-2.5 text-[#696969]">
                  One of <code className="font-mono text-xs">billing</code>,{" "}
                  <code className="font-mono text-xs">technical</code>,{" "}
                  <code className="font-mono text-xs">general</code>,{" "}
                  <code className="font-mono text-xs">account</code>.
                </td>
              </tr>
              <tr>
                <td className="px-4 py-2.5 font-mono text-xs">customer_id</td>
                <td className="px-4 py-2.5 font-mono text-xs text-[#696969]">string (optional)</td>
                <td className="px-4 py-2.5 text-[#696969]">
                  An existing customer in the key&apos;s environment; otherwise{" "}
                  <code className="font-mono text-xs">422 invalid_customer</code>.
                </td>
              </tr>
              <tr>
                <td className="px-4 py-2.5 font-mono text-xs">customer</td>
                <td className="px-4 py-2.5 font-mono text-xs text-[#696969]">object (optional)</td>
                <td className="px-4 py-2.5 text-[#696969]">
                  <code className="font-mono text-xs">
                    {"{"}email, name?, external_id?{"}"}
                  </code>{" "}
                  — found or created in the key&apos;s environment. Use either{" "}
                  <code className="font-mono text-xs">customer_id</code> or{" "}
                  <code className="font-mono text-xs">customer</code>; without both the ticket is
                  not linked.
                </td>
              </tr>
            </tbody>
          </table>
        </div>

        <CodeBlock
          title="Example Request & 201 Response"
          language="json"
          code={`// Request body
{
  "title": "Charged twice on June invoice",
  "message": "Invoice #INV-2041 shows two identical charges.",
  "priority": "high",
  "category": "billing"
}

// 201 Created
{
  "id": "TKT-9F1A2B",
  "title": "Charged twice on June invoice",
  "message": "Invoice #INV-2041 shows two identical charges.",
  "status": "open",
  "priority": "high",
  "category": "billing",
  "source": "api",
  "sentiment": null,
  "summary": null,
  "organization_id": "ORG-DEFAULT000000",
  "customer_id": null,
  "assignee_id": null,
  "sla_due_at": null,
  "first_response_at": null,
  "resolved_at": null,
  "closed_at": null,
  "created_at": "2026-12-01T18:00:00",
  "updated_at": "2026-12-01T18:00:00"
}`}
        />
      </section>

      <section id="get-ticket" className="space-y-4">
        <div className="flex flex-wrap items-center gap-2.5">
          <span className="rounded bg-[#EFECE5] px-2.5 py-0.5 font-mono text-xs font-semibold text-[#191919]">
            GET
          </span>
          <h2 className="font-mono text-lg font-semibold text-[#191919]">
            /v1/tickets/{"{ticket_id}"}
          </h2>
        </div>
        <p className="text-sm leading-relaxed text-[#696969]">
          Retrieves a single ticket by ID. Requires{" "}
          <code className="font-mono text-xs">tickets:read</code> scope. Returns{" "}
          <code className="font-mono text-xs">403 Forbidden</code> if the ticket belongs to a
          different organization, or <code className="font-mono text-xs">404</code> if not found.
        </p>
      </section>

      <section id="ticket-messages" className="space-y-4">
        <div className="flex flex-wrap items-center gap-2.5">
          <span className="rounded bg-[#EFECE5] px-2.5 py-0.5 font-mono text-xs font-semibold text-[#191919]">
            GET
          </span>
          <h2 className="font-mono text-lg font-semibold text-[#191919]">
            /v1/tickets/{"{ticket_id}"}/messages
          </h2>
        </div>
        <p className="text-sm leading-relaxed text-[#696969]">
          The conversation as the customer sees it, oldest first. Requires{" "}
          <code className="font-mono text-xs">tickets:read</code>. Returns{" "}
          <code className="font-mono text-xs">
            {"{"}items, total, page, page_size, pages{"}"}
          </code>
          ; each item has <code className="font-mono text-xs">id</code>,{" "}
          <code className="font-mono text-xs">ticket_id</code>,{" "}
          <code className="font-mono text-xs">sender_type</code> (customer, agent, ai or system),{" "}
          <code className="font-mono text-xs">body</code> and{" "}
          <code className="font-mono text-xs">created_at</code>. Internal notes are never returned.
          The text a ticket was opened with is <code className="font-mono text-xs">message</code> on
          the ticket itself. <code className="font-mono text-xs">404</code> for tickets of other
          organizations or environments.
        </p>
      </section>

      <section id="customers" className="space-y-4">
        <h2 className="text-xl font-semibold text-[#191919]">Customers</h2>
        <p className="text-sm leading-relaxed text-[#696969]">
          Customers are scoped to the API key&apos;s organization and environment: a test key never
          sees production customers. Emails are trimmed and lowercased; one customer per email, and
          per <code className="font-mono text-xs">external_id</code> when you set one.
        </p>
        <div className="overflow-x-auto rounded-lg border border-[#E6E3DD] bg-white">
          <table className="w-full text-left text-xs sm:text-sm">
            <thead className="border-b border-[#E6E3DD] bg-[#F7F6F2] text-xs uppercase tracking-wider text-[#696969]">
              <tr>
                <th className="px-4 py-2.5 font-medium">Endpoint</th>
                <th className="px-4 py-2.5 font-medium">Scope</th>
                <th className="px-4 py-2.5 font-medium">Details</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-[#E6E3DD] text-[#191919]">
              <tr>
                <td className="px-4 py-2.5 font-mono text-xs">GET /v1/customers</td>
                <td className="px-4 py-2.5 font-mono text-xs text-[#696969]">customers:read</td>
                <td className="px-4 py-2.5 text-[#696969]">
                  Paginated{" "}
                  <code className="font-mono text-xs">
                    {"{"}items, total, page, page_size, pages{"}"}
                  </code>
                  . Filters: <code className="font-mono text-xs">search</code> (≤ 200 chars),{" "}
                  <code className="font-mono text-xs">external_id</code>,{" "}
                  <code className="font-mono text-xs">status</code> (default active),{" "}
                  <code className="font-mono text-xs">sort</code>,{" "}
                  <code className="font-mono text-xs">page_size</code> 1–100 (default 25).
                </td>
              </tr>
              <tr>
                <td className="px-4 py-2.5 font-mono text-xs">
                  GET /v1/customers/{"{customer_id}"}
                </td>
                <td className="px-4 py-2.5 font-mono text-xs text-[#696969]">customers:read</td>
                <td className="px-4 py-2.5 text-[#696969]">
                  404 for customers of other organizations or environments. A merged customer
                  answers with <code className="font-mono text-xs">status: "merged"</code> and{" "}
                  <code className="font-mono text-xs">merged_into_id</code>.
                </td>
              </tr>
              <tr>
                <td className="px-4 py-2.5 font-mono text-xs">POST /v1/customers</td>
                <td className="px-4 py-2.5 font-mono text-xs text-[#696969]">customers:write</td>
                <td className="px-4 py-2.5 text-[#696969]">
                  Find or create by <code className="font-mono text-xs">external_id</code>, then{" "}
                  <code className="font-mono text-xs">email</code>. 201 when created, 200 with the
                  existing customer otherwise (existing values are kept; empty ones are filled). An
                  external id and an email that belong to two different customers →{" "}
                  <code className="font-mono text-xs">409 customer_identity_conflict</code>.
                </td>
              </tr>
              <tr>
                <td className="px-4 py-2.5 font-mono text-xs">
                  PATCH /v1/customers/{"{customer_id}"}
                </td>
                <td className="px-4 py-2.5 font-mono text-xs text-[#696969]">customers:write</td>
                <td className="px-4 py-2.5 text-[#696969]">
                  Change <code className="font-mono text-xs">name</code>,{" "}
                  <code className="font-mono text-xs">email</code>,{" "}
                  <code className="font-mono text-xs">company</code>,{" "}
                  <code className="font-mono text-xs">external_id</code> or{" "}
                  <code className="font-mono text-xs">metadata</code> (JSON object, ≤ 16 KB). A
                  clash → <code className="font-mono text-xs">409 customer_exists</code>.
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        <p className="text-sm leading-relaxed text-[#696969]">
          Merging and erasing customers are available in the portal only.
        </p>
      </section>

      <section id="ticket-schema" className="space-y-3">
        <h2 className="text-xl font-semibold text-[#191919]">TicketResponse schema</h2>
        <p className="text-sm leading-relaxed text-[#696969]">
          Both <code className="font-mono text-xs">POST /v1/tickets</code> and{" "}
          <code className="font-mono text-xs">GET /v1/tickets/{"{ticket_id}"}</code> serialize{" "}
          <code className="font-mono text-xs">TicketResponse</code> with status values{" "}
          <code className="font-mono text-xs">open</code>,{" "}
          <code className="font-mono text-xs">in_progress</code>,{" "}
          <code className="font-mono text-xs">waiting_on_customer</code>,{" "}
          <code className="font-mono text-xs">resolved</code>, and{" "}
          <code className="font-mono text-xs">closed</code>.
        </p>
      </section>

      <section id="planned-endpoints" className="space-y-3">
        <h2 className="text-xl font-semibold text-[#191919]">Planned /v1 endpoints</h2>
        <div className="rounded-lg border border-[#E6E3DD] bg-white p-5 text-sm text-[#696969] space-y-2">
          <p>
            The following capabilities are planned for future{" "}
            <code className="font-mono text-xs">/v1</code> releases and are{" "}
            <strong className="text-[#191919]">not yet available</strong> as{" "}
            <code className="font-mono text-xs">X-API-Key</code> endpoints:
          </p>
          <ul className="list-disc space-y-1 pl-5 text-xs sm:text-sm">
            <li>
              Programmatic knowledge document upload and search under{" "}
              <code className="font-mono">/v1/knowledge</code>
            </li>
            <li>
              Direct grounded Q&amp;A generation (
              <code className="font-mono">POST /v1/answers</code>)
            </li>
            <li>Official Python and TypeScript client SDK packages</li>
          </ul>
        </div>
      </section>
    </div>
  );
}
