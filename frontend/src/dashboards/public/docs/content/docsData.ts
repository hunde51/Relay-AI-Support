export type DocHeading = {
  id: string;
  label: string;
};

export type DocPageMeta = {
  slug: string;
  to:
    | "/docs"
    | "/docs/quickstart"
    | "/docs/authentication"
    | "/docs/api-reference"
    | "/docs/errors"
    | "/docs/security";
  group: "Overview" | "Guides" | "Reference";
  title: string;
  summary: string;
  keywords: string[];
  headings: DocHeading[];
};

export const DOC_PAGES: DocPageMeta[] = [
  {
    slug: "introduction",
    to: "/docs",
    group: "Overview",
    title: "Introduction",
    summary:
      "How RelayAI works as API-first support infrastructure, and which endpoints are live vs. planned.",
    keywords: ["overview", "architecture", "v1", "capabilities", "planned"],
    headings: [
      { id: "what-relayai-provides", label: "What RelayAI provides" },
      { id: "integration-model", label: "Integration model" },
      { id: "capability-status", label: "Supported vs. planned APIs" },
      { id: "next-steps", label: "Next steps" },
    ],
  },
  {
    slug: "quickstart",
    to: "/docs/quickstart",
    group: "Guides",
    title: "Quickstart",
    summary:
      "Create an organization, obtain an API key, and send your first POST /v1/tickets request.",
    keywords: ["signup", "api key", "first request", "curl", "python", "javascript"],
    headings: [
      { id: "create-account", label: "1. Create an organization" },
      { id: "create-api-key", label: "2. Generate an API key" },
      { id: "send-first-request", label: "3. Create a ticket via API" },
      { id: "retrieve-ticket", label: "4. Retrieve ticket status" },
    ],
  },
  {
    slug: "authentication",
    to: "/docs/authentication",
    group: "Guides",
    title: "Authentication",
    summary:
      "Authenticate backend requests using X-API-Key, scoped permissions, rotation, and dashboard JWTs.",
    keywords: [
      "x-api-key",
      "bearer",
      "scopes",
      "tickets:write",
      "tickets:read",
      "rotate",
      "revoke",
    ],
    headings: [
      { id: "api-key-header", label: "X-API-Key authentication" },
      { id: "scopes", label: "Key scopes" },
      { id: "rotation-revocation", label: "Rotation and revocation" },
      { id: "user-vs-machine-auth", label: "Machine keys vs. user sessions" },
    ],
  },
  {
    slug: "api-reference",
    to: "/docs/api-reference",
    group: "Reference",
    title: "API Reference",
    summary:
      "Exact request and response schemas for POST /v1/tickets, GET /v1/tickets/{ticket_id}, and planned endpoints.",
    keywords: [
      "openapi",
      "post /v1/tickets",
      "get /v1/tickets",
      "schema",
      "priority",
      "category",
      "webhooks",
    ],
    headings: [
      { id: "base-url", label: "Base URL and headers" },
      { id: "create-ticket", label: "POST /v1/tickets" },
      { id: "get-ticket", label: "GET /v1/tickets/{ticket_id}" },
      { id: "ticket-messages", label: "GET /v1/tickets/{ticket_id}/messages" },
      { id: "ticket-schema", label: "TicketResponse schema" },
      { id: "planned-endpoints", label: "Planned /v1 endpoints" },
    ],
  },
  {
    slug: "errors",
    to: "/docs/errors",
    group: "Reference",
    title: "Errors",
    summary:
      "HTTP status codes, FastAPI validation payloads, plan limit errors, and retry handling.",
    keywords: ["401", "402", "403", "404", "422", "429", "detail", "validation"],
    headings: [
      { id: "error-formats", label: "Error payload shapes" },
      { id: "status-codes", label: "HTTP status codes" },
      { id: "plan-limits", label: "Plan limit responses (402)" },
      { id: "retry-guidance", label: "Handling retries safely" },
    ],
  },
  {
    slug: "security",
    to: "/docs/security",
    group: "Reference",
    title: "Security",
    summary:
      "Implemented credential hashing, company-level tenant isolation, and HMAC webhook verification.",
    keywords: ["sha-256", "bcrypt", "tenant isolation", "hmac", "x-relayai-signature", "secrets"],
    headings: [
      { id: "credential-handling", label: "API key & password storage" },
      { id: "tenant-isolation", label: "Company-level data isolation" },
      { id: "webhook-signatures", label: "Webhook signature verification" },
      { id: "client-guidance", label: "Keeping secrets off public clients" },
    ],
  },
];

export function getDocNavNeighbors(currentTo: DocPageMeta["to"]) {
  const idx = DOC_PAGES.findIndex((p) => p.to === currentTo);
  return {
    prev: idx > 0 ? DOC_PAGES[idx - 1] : null,
    next: idx >= 0 && idx < DOC_PAGES.length - 1 ? DOC_PAGES[idx + 1] : null,
    current: idx >= 0 ? DOC_PAGES[idx] : DOC_PAGES[0],
  };
}
