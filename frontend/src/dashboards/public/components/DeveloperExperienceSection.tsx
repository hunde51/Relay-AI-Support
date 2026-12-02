import { useState } from "react";
import { Link } from "@tanstack/react-router";
import { ArrowRight } from "lucide-react";
import { CodeBlock } from "./CodeBlock";

type LangTab = "python" | "javascript" | "curl";

const EXAMPLES: Record<
  LangTab,
  { label: string; lang: "python" | "javascript" | "bash"; code: string }
> = {
  python: {
    label: "Python",
    lang: "python",
    code: `import os
import httpx

response = httpx.post(
    "http://localhost:8000/v1/tickets",
    headers={"X-API-Key": os.environ["RELAYAI_API_KEY"]},
    json={
        "title": "Unable to export monthly invoice",
        "message": "Customer gets a 403 when downloading June PDF.",
        "priority": "high",
        "category": "billing",
    },
    timeout=10.0,
)
response.raise_for_status()
ticket = response.json()
print(ticket["id"], ticket["status"])`,
  },
  javascript: {
    label: "JavaScript",
    lang: "javascript",
    code: `const response = await fetch("http://localhost:8000/v1/tickets", {
  method: "POST",
  headers: {
    "Content-Type": "application/json",
    "X-API-Key": process.env.RELAYAI_API_KEY,
  },
  body: JSON.stringify({
    title: "Unable to export monthly invoice",
    message: "Customer gets a 403 when downloading June PDF.",
    priority: "high",
    category: "billing",
  }),
});

if (!response.ok) throw new Error(\`HTTP \${response.status}\`);
const ticket = await response.json();
console.log(ticket.id, ticket.status);`,
  },
  curl: {
    label: "cURL",
    lang: "bash",
    code: `curl -X POST http://localhost:8000/v1/tickets \\
  -H "Content-Type: application/json" \\
  -H "X-API-Key: $RELAYAI_API_KEY" \\
  -d '{
    "title": "Unable to export monthly invoice",
    "message": "Customer gets a 403 when downloading June PDF.",
    "priority": "high",
    "category": "billing"
  }'`,
  },
};

const RESPONSE_SAMPLE = `{
  "id": "TKT-A1B2C3",
  "title": "Unable to export monthly invoice",
  "message": "Customer gets a 403 when downloading June PDF.",
  "status": "open",
  "priority": "high",
  "category": "billing",
  "source": "api",
  "sentiment": null,
  "summary": null,
  "organization_id": "ORG-9C1B2D04E8A1",
  "customer_id": null,
  "assignee_id": null,
  "sla_due_at": null,
  "first_response_at": null,
  "resolved_at": null,
  "closed_at": null,
  "created_at": "2026-12-01T18:10:00",
  "updated_at": "2026-12-01T18:10:00"
}`;

export function DeveloperExperienceSection() {
  const [tab, setTab] = useState<LangTab>("python");
  const current = EXAMPLES[tab];

  return (
    <div className="space-y-6">
      <div className="grid grid-cols-1 gap-6 lg:grid-cols-12">
        <div className="lg:col-span-7 space-y-3">
          <div
            role="tablist"
            aria-label="API code examples by language"
            className="inline-flex rounded-lg border border-[#E6E3DD] bg-white p-1"
          >
            {(Object.keys(EXAMPLES) as LangTab[]).map((key) => {
              const selected = tab === key;
              return (
                <button
                  key={key}
                  type="button"
                  role="tab"
                  aria-selected={selected}
                  onClick={() => setTab(key)}
                  className={`rounded-md px-3.5 py-1.5 text-xs font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#9C3D32] ${
                    selected ? "bg-[#191919] text-white" : "text-[#696969] hover:text-[#191919]"
                  }`}
                >
                  {EXAMPLES[key].label}
                </button>
              );
            })}
          </div>

          <CodeBlock
            title={`${current.label} — POST /v1/tickets`}
            language={current.lang}
            code={current.code}
          />
        </div>

        <div className="lg:col-span-5 flex flex-col justify-between space-y-3">
          <div className="lg:pt-10">
            <CodeBlock
              title="201 Created — TicketResponse"
              language="json"
              code={RESPONSE_SAMPLE}
            />
          </div>
        </div>
      </div>

      <div>
        <Link
          to="/docs/api-reference"
          className="inline-flex items-center gap-1.5 text-sm font-medium text-[#9C3D32] hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#9C3D32] rounded"
        >
          Explore API documentation
          <ArrowRight className="h-4 w-4" />
        </Link>
      </div>
    </div>
  );
}
