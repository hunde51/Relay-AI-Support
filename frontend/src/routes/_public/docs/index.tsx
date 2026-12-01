import { createFileRoute, Link } from "@tanstack/react-router";
import { ArrowRight } from "lucide-react";

export const Route = createFileRoute("/_public/docs/")({
  head: () => ({
    meta: [
      { title: "Documentation — RelayAI" },
      {
        name: "description",
        content: "Developer documentation for integrating RelayAI into your application backend.",
      },
    ],
  }),
  component: DocsIndexPage,
});

function DocsIndexPage() {
  return (
    <div className="space-y-8">
      <header className="space-y-3 border-b border-[#E6E3DD] pb-6">
        <div className="font-mono text-xs font-medium uppercase tracking-wider text-[#9C3D32]">
          Overview
        </div>
        <h1 className="text-3xl font-semibold tracking-tight text-[#191919]">
          RelayAI Documentation
        </h1>
        <p className="text-base leading-relaxed text-[#696969]">
          RelayAI provides an API-first backend for customer support intake, company knowledge
          indexing, and human-reviewed AI workflows.
        </p>
      </header>

      <section id="what-relayai-provides" className="space-y-3">
        <h2 className="text-xl font-semibold text-[#191919]">What RelayAI provides</h2>
        <p className="text-sm leading-relaxed text-[#696969]">
          Instead of sending your end users to an external portal, your application backend calls
          RelayAI&apos;s versioned HTTP API using a company-scoped{" "}
          <code className="rounded bg-[#EFECE5] px-1.5 py-0.5 font-mono text-xs text-[#191919]">
            X-API-Key
          </code>{" "}
          credential. Each organization owns its own tickets, API keys, knowledge documents, and
          webhook endpoints.
        </p>
      </section>

      <section id="integration-model" className="space-y-3">
        <h2 className="text-xl font-semibold text-[#191919]">Integration model</h2>
        <ol className="list-decimal space-y-2 pl-5 text-sm leading-relaxed text-[#696969]">
          <li>Create an organization account from the signup page.</li>
          <li>Generate a scoped API key in workspace settings and store it on your backend.</li>
          <li>
            Send support requests from your server to{" "}
            <code className="rounded bg-[#EFECE5] px-1.5 py-0.5 font-mono text-xs text-[#191919]">
              POST /v1/tickets
            </code>{" "}
            and check ticket state via{" "}
            <code className="rounded bg-[#EFECE5] px-1.5 py-0.5 font-mono text-xs text-[#191919]">
              GET /v1/tickets/{"{ticket_id}"}
            </code>
            .
          </li>
          <li>Optionally register HTTPS webhook endpoints to receive signed lifecycle events.</li>
        </ol>
      </section>

      <section id="capability-status" className="space-y-3">
        <h2 className="text-xl font-semibold text-[#191919]">Supported vs. planned APIs</h2>
        <div className="overflow-x-auto rounded-lg border border-[#E6E3DD] bg-white">
          <table className="w-full text-left text-xs sm:text-sm">
            <thead className="border-b border-[#E6E3DD] bg-[#F7F6F2] text-xs uppercase tracking-wider text-[#696969]">
              <tr>
                <th className="px-4 py-2.5 font-medium">Capability</th>
                <th className="px-4 py-2.5 font-medium">Interface</th>
                <th className="px-4 py-2.5 font-medium">Status</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-[#E6E3DD] text-[#191919]">
              <tr>
                <td className="px-4 py-3">External ticket creation &amp; lookup</td>
                <td className="px-4 py-3 font-mono text-xs">
                  POST /v1/tickets, GET /v1/tickets/{"{id}"}
                </td>
                <td className="px-4 py-3">
                  <span className="rounded-full bg-[#23865B]/10 px-2 py-0.5 text-xs font-medium text-[#23865B]">
                    Available
                  </span>
                </td>
              </tr>
              <tr>
                <td className="px-4 py-3">Scoped API keys &amp; rotation</td>
                <td className="px-4 py-3 font-mono text-xs">
                  X-API-Key (tickets:write, tickets:read)
                </td>
                <td className="px-4 py-3">
                  <span className="rounded-full bg-[#23865B]/10 px-2 py-0.5 text-xs font-medium text-[#23865B]">
                    Available
                  </span>
                </td>
              </tr>
              <tr>
                <td className="px-4 py-3">Signed outgoing webhooks</td>
                <td className="px-4 py-3 font-mono text-xs">X-RelayAI-Signature (HMAC-SHA256)</td>
                <td className="px-4 py-3">
                  <span className="rounded-full bg-[#23865B]/10 px-2 py-0.5 text-xs font-medium text-[#23865B]">
                    Available
                  </span>
                </td>
              </tr>
              <tr>
                <td className="px-4 py-3">Knowledge ingestion &amp; retrieval</td>
                <td className="px-4 py-3 font-mono text-xs">Workspace /knowledge/* (JWT)</td>
                <td className="px-4 py-3">
                  <span className="rounded-full bg-[#EFECE5] px-2 py-0.5 text-xs font-medium text-[#696969]">
                    Workspace only · /v1 planned
                  </span>
                </td>
              </tr>
              <tr>
                <td className="px-4 py-3">Direct grounded answer API &amp; official SDKs</td>
                <td className="px-4 py-3 font-mono text-xs">POST /v1/answers, Python/JS SDKs</td>
                <td className="px-4 py-3">
                  <span className="rounded-full bg-[#EFECE5] px-2 py-0.5 text-xs font-medium text-[#696969]">
                    Planned
                  </span>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>

      <section id="next-steps" className="grid grid-cols-1 gap-4 sm:grid-cols-2">
        <Link
          to="/docs/quickstart"
          className="rounded-lg border border-[#E6E3DD] bg-white p-5 transition-colors hover:border-[#CFCAC0]"
        >
          <div className="flex items-center justify-between font-medium text-[#191919]">
            <span>Quickstart</span>
            <ArrowRight className="h-4 w-4 text-[#9C3D32]" />
          </div>
          <p className="mt-1 text-xs text-[#696969]">
            Make your first authenticated API request in a few minutes.
          </p>
        </Link>
        <Link
          to="/docs/api-reference"
          className="rounded-lg border border-[#E6E3DD] bg-white p-5 transition-colors hover:border-[#CFCAC0]"
        >
          <div className="flex items-center justify-between font-medium text-[#191919]">
            <span>API Reference</span>
            <ArrowRight className="h-4 w-4 text-[#9C3D32]" />
          </div>
          <p className="mt-1 text-xs text-[#696969]">
            Inspect request bodies, response schemas, and status codes.
          </p>
        </Link>
      </section>
    </div>
  );
}
