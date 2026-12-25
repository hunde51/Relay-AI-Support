import { ENDPOINTS } from "@/lib/apiReference";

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
      "Every /v1 endpoint for tickets, knowledge and customers: parameters, request bodies, code in five languages, responses, limits and retries.",
    keywords: [
      ...ENDPOINTS.map((e) => `${e.method.toLowerCase()} ${e.path}`),
      "idempotency-key",
      "pagination",
      "rate limit",
      "retry",
      "curl",
      "node.js",
      "python",
      "php",
      "go",
    ],
    headings: [
      { id: "base-url", label: "Base URL and authentication" },
      ...ENDPOINTS.map((e) => ({ id: e.id, label: e.label })),
      { id: "idempotency", label: "Idempotency" },
      { id: "pagination", label: "Pagination" },
      { id: "limits", label: "Limits" },
      { id: "timeouts-retries", label: "Timeouts and retries" },
    ],
  },
  {
    slug: "errors",
    to: "/docs/errors",
    group: "Reference",
    title: "Errors",
    summary:
      "The error object every /v1 error returns, each error code, and which errors to retry.",
    keywords: ["401", "402", "403", "404", "409", "422", "429", "503", "error.code", "request_id"],
    headings: [
      { id: "error-object", label: "The error object" },
      { id: "status-codes", label: "Status codes and error codes" },
      { id: "retry-guidance", label: "Which errors to retry" },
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
