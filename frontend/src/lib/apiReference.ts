// The RelayAI public API (/v1), as implemented in backend/app/api/external.py.
//
// Plain TypeScript with no imports, so the same catalogue and code generators that the portal shows
// can be loaded by Node (type stripping) to execute every example against a running backend.
// Example responses were captured from the real API; only the ids and timestamps differ per call.

export type Method = "GET" | "POST" | "PATCH";
export type Group = "Tickets" | "Knowledge" | "Customers";

export type Param = {
  name: string;
  in: "path" | "query" | "body" | "header";
  type: string;
  required?: boolean;
  description: string;
};

export type QueryInput = {
  name: string;
  placeholder?: string;
  options?: readonly string[];
  def?: string;
};

export type Endpoint = {
  id: string;
  group: Group;
  method: Method;
  /** Path template; `{ticket_id}` / `{customer_id}` are filled from the form. */
  path: string;
  pathParam?: { name: "ticket_id" | "customer_id"; source: "ticket" | "customer"; example: string };
  scope: string;
  label: string;
  /** One line: what the call is for. */
  summary: string;
  params: Param[];
  query?: QueryInput[];
  body?: Record<string, unknown>;
  idempotent?: boolean;
  paginated?: boolean;
  /** A successful response returns this kind of object; its id is offered to later requests. */
  produces?: "ticket" | "customer";
  success: string;
  example: unknown;
  /** Status codes this endpoint can answer besides the ones every endpoint shares (401, 403, 429). */
  errors: string[];
};

// ── Shared pieces ────────────────────────────────────────────────────────────

const PAGE_PARAMS: Param[] = [
  { name: "page", in: "query", type: "integer ≥ 1", description: "Page number. Default 1." },
  {
    name: "page_size",
    in: "query",
    type: "integer 1–100",
    description: "Items per page. Default 25.",
  },
];
const PAGE_INPUTS: QueryInput[] = [
  { name: "page", def: "1" },
  { name: "page_size", def: "25", placeholder: "1–100" },
];

const TICKET_EXAMPLE = {
  id: "TKT-9161430286",
  title: "Cannot sign in",
  message: "I get an error after entering my password.",
  status: "open",
  priority: "high",
  category: "account",
  source: "api",
  environment: "test",
  sentiment: null,
  summary: null,
  organization_id: "ORG-ADAA6194F6CF",
  customer_id: "CUS-6A143C13B85F",
  assignee_id: null,
  sla_due_at: "2026-12-26T13:36:31.318586",
  first_response_at: null,
  resolved_at: null,
  closed_at: null,
  created_at: "2026-12-25T13:36:31.318586",
  updated_at: "2026-12-25T13:36:31.318586",
  sla_breached: false,
  sla_remaining_seconds: 86399,
};

const MESSAGE_EXAMPLE = {
  id: "MSG-E1F674DC6202",
  ticket_id: "TKT-9161430286",
  sender_type: "customer",
  body: "I reset my password but still cannot sign in.",
  created_at: "2026-12-25T13:36:31.448477",
};

const CUSTOMER_EXAMPLE = {
  id: "CUS-34CAF89BC495",
  name: "Sam Lee",
  email: "sam@example.com",
  company: "Acme Inc",
  external_id: "user_456",
  metadata: { plan: "pro" },
  environment: "test",
  status: "active",
  merged_into_id: null,
  archived_at: null,
  erased_at: null,
  ticket_count: 0,
  last_ticket_at: null,
  created_at: "2026-12-25T13:36:35.289539",
  updated_at: "2026-12-25T13:36:35.289539",
};

const TICKET_ID: Param = {
  name: "ticket_id",
  in: "path",
  type: "string",
  required: true,
  description: "Ticket id, e.g. TKT-9161430286.",
};
const CUSTOMER_ID: Param = {
  name: "customer_id",
  in: "path",
  type: "string",
  required: true,
  description: "Customer id, e.g. CUS-34CAF89BC495.",
};

// ── Endpoints ────────────────────────────────────────────────────────────────

export const ENDPOINTS: Endpoint[] = [
  {
    id: "ticket-create",
    group: "Tickets",
    method: "POST",
    path: "/v1/tickets",
    scope: "tickets:write",
    label: "Create a ticket",
    summary:
      "Open a support ticket for a customer. RelayAI answers it from your knowledge base when it is at least 70% sure (adjustable in Settings → AI); otherwise it hands the ticket to your team.",
    params: [
      {
        name: "title",
        in: "body",
        type: "string 1–200",
        required: true,
        description: "Short subject.",
      },
      {
        name: "message",
        in: "body",
        type: "string 1–20000",
        required: true,
        description: "The customer's first message.",
      },
      {
        name: "priority",
        in: "body",
        type: "low | medium | high | critical",
        description: "Default medium.",
      },
      {
        name: "category",
        in: "body",
        type: "billing | technical | general | account",
        description: "Default general.",
      },
      {
        name: "customer",
        in: "body",
        type: "object",
        description: "{ email (required), name, external_id }: found by email or created.",
      },
      {
        name: "customer_id",
        in: "body",
        type: "string",
        description: "An existing CUS- id instead of customer. Not both.",
      },
      {
        name: "Idempotency-Key",
        in: "header",
        type: "string",
        description:
          "Same key within 24 h returns the first ticket (200, Idempotent-Replay: true).",
      },
    ],
    idempotent: true,
    produces: "ticket",
    body: {
      title: "Cannot sign in",
      message: "I get an error after entering my password.",
      priority: "high",
      category: "account",
      customer: { email: "jane@example.com", name: "Jane Doe", external_id: "user_123" },
    },
    success: "201 Created (200 on an idempotent replay)",
    example: TICKET_EXAMPLE,
    errors: ["402", "409", "422"],
  },
  {
    id: "ticket-get",
    group: "Tickets",
    method: "GET",
    path: "/v1/tickets/{ticket_id}",
    pathParam: { name: "ticket_id", source: "ticket", example: "TKT-…" },
    scope: "tickets:read",
    label: "Get a ticket",
    summary:
      "Read a ticket's status (open, in_progress, waiting_on_customer, resolved, closed), priority, SLA and timestamps. waiting_on_customer means a reply was sent.",
    params: [TICKET_ID],
    success: "200 OK",
    example: TICKET_EXAMPLE,
    errors: ["404"],
  },
  {
    id: "ticket-messages",
    group: "Tickets",
    method: "GET",
    path: "/v1/tickets/{ticket_id}/messages",
    pathParam: { name: "ticket_id", source: "ticket", example: "TKT-…" },
    scope: "tickets:read",
    label: "Ticket conversation",
    summary:
      "Everything the customer can see after the opening message, oldest first. sender_type is customer, agent, ai or system; AI replies may cite sources as [1]. Internal notes are never returned.",
    params: [TICKET_ID, ...PAGE_PARAMS],
    query: PAGE_INPUTS,
    paginated: true,
    success: "200 OK",
    example: { items: [MESSAGE_EXAMPLE], total: 1, page: 1, page_size: 25, pages: 1 },
    errors: ["404", "422"],
  },
  {
    id: "ticket-reply",
    group: "Tickets",
    method: "POST",
    path: "/v1/tickets/{ticket_id}/messages",
    pathParam: { name: "ticket_id", source: "ticket", example: "TKT-…" },
    scope: "tickets:write",
    label: "Add a message",
    summary:
      "Send the customer's follow-up. A resolved ticket reopens, a waiting one moves to in progress, and AI answers again when it is on for API tickets.",
    params: [
      TICKET_ID,
      {
        name: "body",
        in: "body",
        type: "string 1–20000",
        required: true,
        description: "The customer's message.",
      },
      {
        name: "Idempotency-Key",
        in: "header",
        type: "string ≤ 255",
        description:
          "Same key within 24 h returns the first message (200, Idempotent-Replay: true), never a copy.",
      },
    ],
    idempotent: true,
    body: { body: "I reset my password but still cannot sign in." },
    success: "201 Created (200 on an idempotent replay)",
    example: MESSAGE_EXAMPLE,
    errors: ["404", "409", "422"],
  },
  {
    id: "kb-search",
    group: "Knowledge",
    method: "POST",
    path: "/v1/knowledge/search",
    scope: "knowledge:read",
    label: "Search knowledge",
    summary:
      "Find the passages of your uploaded documents that answer a question, best match first, with a citation for each.",
    params: [
      {
        name: "query",
        in: "body",
        type: "string 1–2000",
        required: true,
        description: "The question or search text.",
      },
      {
        name: "top_k",
        in: "body",
        type: "integer 1–20",
        description: "How many passages. Default 5.",
      },
      {
        name: "source_id",
        in: "body",
        type: "string",
        description: "Only search one knowledge source (SRC- id).",
      },
    ],
    body: { query: "How long do refunds take?", top_k: 5 },
    success: "200 OK",
    example: {
      query: "How long do refunds take?",
      results: [
        {
          chunk_id: "ING-21EA9E9AFF46-0",
          document_id: "DOC-C5988CC52136",
          version_id: "KDV-2B7708FDD7CA",
          version_number: 1,
          title: "refunds.txt",
          source: "Uploads",
          source_id: "SRC-9C6DDCCEEC82",
          chunk_index: 0,
          page_start: null,
          page_end: null,
          char_start: 0,
          char_end: 175,
          content_hash: "95c412307f608a60b85c0848a93576e423179fd4f75824a74bab2d8ec7dc2d03",
          content:
            "Refund policy\n\nRefunds are processed within 5 business days after approval. Annual plans can be refunded within 30 days of purchase. Contact billing support to start a refund.",
          score: 0.6554,
          citation: {
            document_id: "DOC-C5988CC52136",
            version_id: "KDV-2B7708FDD7CA",
            chunk_id: "ING-21EA9E9AFF46-0",
            source: "Uploads",
            page_start: null,
            page_end: null,
            char_start: 0,
            char_end: 175,
          },
        },
      ],
    },
    errors: ["404", "422", "503"],
  },
  {
    id: "kb-docs",
    group: "Knowledge",
    method: "GET",
    path: "/v1/knowledge/documents",
    scope: "knowledge:read",
    label: "List documents",
    summary:
      "Your uploaded documents, newest first. Only documents with searchable: true are used by search and AI.",
    params: [],
    success: "200 OK",
    example: [
      {
        id: "DOC-C5988CC52136",
        title: "refunds.txt",
        content_type: "text/plain",
        status: "ingested",
        searchable: true,
        active_version_id: "KDV-2B7708FDD7CA",
        source_id: "SRC-9C6DDCCEEC82",
        environment: "test",
        created_at: "2026-12-25T13:36:11.906187",
        updated_at: "2026-12-25T13:36:14.953769",
      },
    ],
    errors: [],
  },
  {
    id: "customer-create",
    group: "Customers",
    method: "POST",
    path: "/v1/customers",
    scope: "customers:write",
    label: "Create a customer",
    summary:
      "Add one of your users as a customer. If the email is already known you get that customer back (200) and only its empty fields are filled.",
    params: [
      {
        name: "email",
        in: "body",
        type: "string ≤ 320",
        required: true,
        description: "Unique per environment.",
      },
      {
        name: "name",
        in: "body",
        type: "string ≤ 200",
        description: "Default: the part of the email before @.",
      },
      { name: "company", in: "body", type: "string ≤ 200", description: "" },
      {
        name: "external_id",
        in: "body",
        type: "string ≤ 255",
        description: "Your own user id, to find them later.",
      },
      {
        name: "metadata",
        in: "body",
        type: "object ≤ 16 KB",
        description: "Any JSON you want to keep with them.",
      },
    ],
    produces: "customer",
    body: {
      email: "sam@example.com",
      name: "Sam Lee",
      company: "Acme Inc",
      external_id: "user_456",
      metadata: { plan: "pro" },
    },
    success: "201 Created (200 if it already existed)",
    example: CUSTOMER_EXAMPLE,
    errors: ["409", "422"],
  },
  {
    id: "customer-list",
    group: "Customers",
    method: "GET",
    path: "/v1/customers",
    scope: "customers:read",
    label: "List customers",
    summary: "Search and page through your customers.",
    params: [
      { name: "search", in: "query", type: "string ≤ 200", description: "Matches name or email." },
      {
        name: "external_id",
        in: "query",
        type: "string",
        description: "Exact match on your user id.",
      },
      {
        name: "status",
        in: "query",
        type: "active | archived | merged | erased | all",
        description: "Default active.",
      },
      {
        name: "sort",
        in: "query",
        type: "created_at_desc | created_at_asc | name_asc",
        description: "Default created_at_desc.",
      },
      ...PAGE_PARAMS,
    ],
    query: [
      { name: "search", placeholder: "name or email" },
      { name: "external_id", placeholder: "your user id" },
      { name: "status", def: "active", options: ["active", "archived", "merged", "erased", "all"] },
      {
        name: "sort",
        def: "created_at_desc",
        options: ["created_at_desc", "created_at_asc", "name_asc"],
      },
      ...PAGE_INPUTS,
    ],
    paginated: true,
    success: "200 OK",
    example: { items: [CUSTOMER_EXAMPLE], total: 1, page: 1, page_size: 25, pages: 1 },
    errors: ["422"],
  },
  {
    id: "customer-get",
    group: "Customers",
    method: "GET",
    path: "/v1/customers/{customer_id}",
    pathParam: { name: "customer_id", source: "customer", example: "CUS-…" },
    scope: "customers:read",
    label: "Get a customer",
    summary: "Read one customer, with their ticket count and last ticket time.",
    params: [CUSTOMER_ID],
    success: "200 OK",
    example: CUSTOMER_EXAMPLE,
    errors: ["404"],
  },
  {
    id: "customer-update",
    group: "Customers",
    method: "PATCH",
    path: "/v1/customers/{customer_id}",
    pathParam: { name: "customer_id", source: "customer", example: "CUS-…" },
    scope: "customers:write",
    label: "Update a customer",
    summary: "Change only the fields you send. null clears company, external_id or metadata.",
    params: [
      CUSTOMER_ID,
      {
        name: "name, email, company, external_id, metadata",
        in: "body",
        type: "as on create",
        description: "Any subset.",
      },
    ],
    produces: "customer",
    body: { company: "Acme Corporation" },
    success: "200 OK",
    example: { ...CUSTOMER_EXAMPLE, company: "Acme Corporation" },
    errors: ["404", "409", "422"],
  },
];

export const GROUPS: Group[] = ["Tickets", "Knowledge", "Customers"];

// ── Errors ───────────────────────────────────────────────────────────────────

export type ApiError = { status: string; meaning: string; codes: string; action: string };

/**
 * Every /v1 error answers {"detail": …, "error": {"code", "message", "status", "request_id", …}}.
 * Read `error`: it has the same shape for every error. `detail` is kept for older clients.
 */
export const ERRORS: ApiError[] = [
  {
    status: "401",
    meaning: "No key, or the key is invalid, expired or revoked",
    codes: "api_key_required · invalid_api_key",
    action:
      "Check RELAYAI_API_KEY on your server; create a new key if it was revoked or expired. Don't retry.",
  },
  {
    status: "402",
    meaning: "Your company's monthly ticket limit is reached",
    codes: "ticket_limit_exceeded",
    action: "Upgrade the plan in the portal, or wait for next month. Don't retry.",
  },
  {
    status: "403",
    meaning:
      "The key lacks this endpoint's scope (error.scope names it), or the company is suspended",
    codes: "missing_scope · organization_suspended",
    action: "Create a key with the scope shown on the endpoint. Don't retry.",
  },
  {
    status: "404",
    meaning: "Not found for this key: other companies' and other environments' data looks absent",
    codes: "ticket_not_found · customer_not_found · source_not_found · not_found",
    action: "Test keys only see test data and live keys only live data.",
  },
  {
    status: "409",
    meaning: "Conflict with the current state",
    codes: "ticket_closed · customer_exists · customer_identity_conflict · idempotency_key_reused",
    action:
      "Closed tickets take no messages: create a new ticket. customer_exists carries the customer_id. Use a new Idempotency-Key for a different request.",
  },
  {
    status: "422",
    meaning: "Invalid request fields (error.field_errors names each one)",
    codes: "validation_error · invalid_customer · invalid_idempotency_key",
    action: "Fix the fields named in field_errors. Don't retry unchanged.",
  },
  {
    status: "429",
    meaning: "Rate limit, or the monthly API quota (live keys) is used up",
    codes: "rate_limit_exceeded · monthly_quota_exceeded",
    action:
      "Wait error.retry_after (= Retry-After) seconds, then retry. Quota: upgrade or wait for next month.",
  },
  {
    status: "503",
    meaning: "Knowledge search is temporarily unavailable",
    codes: "search_unavailable",
    action: "Retry with backoff (1 s, 2 s, 4 s).",
  },
];

/** The shape of a real error (403 from POST /v1/tickets with a knowledge:read-only key); the id is an example. */
export const ERROR_EXAMPLE = {
  detail: "tickets:write scope required",
  error: {
    code: "missing_scope",
    message: "tickets:write scope required",
    status: 403,
    request_id: "0b1e4c2f9a8d4e57b3c6a1d2e9f07c44",
    scope: "tickets:write",
  },
};

/** Requests per minute per key (API_KEY_RATE_LIMIT_{PRODUCTION,TEST}_PER_MINUTE); a plan may set less. */
export const KEY_RATE_LIMITS = { live: 300, test: 30 } as const;

// ── URL + code generation ────────────────────────────────────────────────────

export const LANGUAGES = ["cURL", "Node.js", "Python", "PHP", "Go"] as const;
export type Language = (typeof LANGUAGES)[number];

export function buildUrl(
  base: string,
  e: Endpoint,
  pathId: string,
  query: Record<string, string>,
): string {
  let path = e.path;
  if (e.pathParam) {
    path = path.replace(
      `{${e.pathParam.name}}`,
      pathId ? encodeURIComponent(pathId) : `{${e.pathParam.name}}`,
    );
  }
  const qs = new URLSearchParams(
    Object.entries(query).filter(([, v]) => v.trim() !== ""),
  ).toString();
  return `${base.replace(/\/$/, "")}${path}${qs ? `?${qs}` : ""}`;
}

const EXAMPLE_IDS = { ticket: TICKET_EXAMPLE.id, customer: CUSTOMER_EXAMPLE.id } as const;

/** The endpoint's URL for an example: ids from the example responses, query fields at their defaults. */
export function exampleUrl(base: string, e: Endpoint): string {
  const query = Object.fromEntries((e.query ?? []).map((q) => [q.name, q.def ?? ""]));
  return buildUrl(base, e, e.pathParam ? EXAMPLE_IDS[e.pathParam.source] : "", query);
}

function pad(n: number) {
  return " ".repeat(n);
}

function isPlainObject(v: unknown): v is Record<string, unknown> {
  return typeof v === "object" && v !== null && !Array.isArray(v);
}

/** A Python literal (dict/list/str/number/True/False/None), indented by 4. */
export function pyLiteral(v: unknown, depth = 0): string {
  if (v === null || v === undefined) return "None";
  if (v === true) return "True";
  if (v === false) return "False";
  if (typeof v === "number") return String(v);
  if (typeof v === "string") return JSON.stringify(v);
  const inner = pad((depth + 1) * 4);
  const close = pad(depth * 4);
  if (Array.isArray(v)) {
    if (!v.length) return "[]";
    return `[\n${v.map((x) => inner + pyLiteral(x, depth + 1)).join(",\n")},\n${close}]`;
  }
  const entries = Object.entries(v as Record<string, unknown>);
  if (!entries.length) return "{}";
  return `{\n${entries.map(([k, x]) => `${inner}${JSON.stringify(k)}: ${pyLiteral(x, depth + 1)}`).join(",\n")},\n${close}}`;
}

function phpString(s: string): string {
  return `'${s.replace(/\\/g, "\\\\").replace(/'/g, "\\'")}'`;
}

/** A PHP literal: associative arrays for objects (stdClass when empty, so it encodes as {}). */
export function phpLiteral(v: unknown, depth = 0): string {
  if (v === null || v === undefined) return "null";
  if (v === true) return "true";
  if (v === false) return "false";
  if (typeof v === "number") return String(v);
  if (typeof v === "string") return phpString(v);
  const inner = pad((depth + 1) * 4);
  const close = pad(depth * 4);
  if (Array.isArray(v)) {
    if (!v.length) return "[]";
    return `[\n${v.map((x) => inner + phpLiteral(x, depth + 1)).join(",\n")},\n${close}]`;
  }
  const entries = Object.entries(v as Record<string, unknown>);
  if (!entries.length) return "new \\stdClass()";
  return `[\n${entries.map(([k, x]) => `${inner}${phpString(k)} => ${phpLiteral(x, depth + 1)}`).join(",\n")},\n${close}]`;
}

function goString(json: string): string {
  // A raw string keeps the JSON readable; fall back to a quoted literal if it contains a backtick.
  return json.includes("`") ? JSON.stringify(json) : `\`${json}\``;
}

export function snippet(e: Endpoint, lang: Language, url: string, body?: unknown): string {
  const hasBody = body !== undefined && e.method !== "GET";
  switch (lang) {
    case "cURL": {
      const lines = [
        `curl -X ${e.method} "${url}"`,
        `  --max-time 30`,
        `  -H "X-API-Key: $RELAYAI_API_KEY"`,
      ];
      if (hasBody) lines.push(`  -H "Content-Type: application/json"`);
      if (e.idempotent) lines.push(`  -H "Idempotency-Key: $(uuidgen)"`);
      if (hasBody) lines.push(`  -d '${JSON.stringify(body).replace(/'/g, "'\\''")}'`);
      return lines.join(" \\\n");
    }
    case "Node.js": {
      const headers = [`    "X-API-Key": process.env.RELAYAI_API_KEY,`];
      if (hasBody) headers.push(`    "Content-Type": "application/json",`);
      if (e.idempotent) headers.push(`    "Idempotency-Key": randomUUID(),`);
      const json = hasBody ? JSON.stringify(body, null, 2).split("\n").join("\n  ") : "";
      return [
        `// Node.js 18+, ES module (save as .mjs)`,
        ...(e.idempotent ? [`import { randomUUID } from "node:crypto";`, ``] : []),
        `const res = await fetch("${url}", {`,
        `  method: "${e.method}",`,
        `  headers: {`,
        ...headers,
        `  },`,
        ...(hasBody ? [`  body: JSON.stringify(${json}),`] : []),
        `  signal: AbortSignal.timeout(30_000),`,
        `});`,
        `if (!res.ok) throw new Error(\`RelayAI \${res.status}: \${await res.text()}\`);`,
        `const data = await res.json();`,
      ].join("\n");
    }
    case "Python": {
      const headers = [`"X-API-Key": os.environ["RELAYAI_API_KEY"]`];
      if (e.idempotent) headers.push(`"Idempotency-Key": str(uuid.uuid4())`);
      return [
        `# pip install requests`,
        e.idempotent ? "import os, uuid, requests" : "import os, requests",
        "",
        `res = requests.${e.method.toLowerCase()}(`,
        `    "${url}",`,
        `    headers={${headers.join(", ")}},`,
        ...(hasBody ? [`    json=${pyLiteral(body, 1)},`] : []),
        `    timeout=30,`,
        `)`,
        `res.raise_for_status()`,
        `data = res.json()`,
      ].join("\n");
    }
    case "PHP": {
      const headers = [`        'X-API-Key: ' . getenv('RELAYAI_API_KEY'),`];
      if (hasBody) headers.push(`        'Content-Type: application/json',`);
      if (e.idempotent) headers.push(`        'Idempotency-Key: ' . bin2hex(random_bytes(16)),`);
      return [
        `<?php`,
        `// PHP 8+ with the curl extension`,
        `$ch = curl_init('${url}');`,
        `curl_setopt_array($ch, [`,
        `    CURLOPT_CUSTOMREQUEST => '${e.method}',`,
        `    CURLOPT_HTTPHEADER => [`,
        ...headers,
        `    ],`,
        ...(hasBody
          ? [`    CURLOPT_POSTFIELDS => json_encode(${phpLiteral(body, 1)}, JSON_THROW_ON_ERROR),`]
          : []),
        `    CURLOPT_RETURNTRANSFER => true,`,
        `    CURLOPT_TIMEOUT => 30,`,
        `]);`,
        `$body = curl_exec($ch);`,
        `if ($body === false) {`,
        `    throw new RuntimeException(curl_error($ch));`,
        `}`,
        `$status = curl_getinfo($ch, CURLINFO_RESPONSE_CODE);`,
        `if ($status >= 400) {`,
        `    throw new RuntimeException("RelayAI $status: $body");`,
        `}`,
        `$data = json_decode($body, true, 512, JSON_THROW_ON_ERROR);`,
      ].join("\n");
    }
    case "Go": {
      const imports = [
        ...(hasBody ? ["bytes"] : []),
        ...(e.idempotent ? ["crypto/rand", "encoding/hex"] : []),
        "encoding/json",
        "fmt",
        "io",
        "log",
        "net/http",
        "os",
        "time",
      ];
      const lines = [
        `package main`,
        ``,
        `import (`,
        ...imports.map((i) => `\t"${i}"`),
        `)`,
        ``,
        `func main() {`,
      ];
      if (hasBody) {
        lines.push(`\tpayload := []byte(${goString(JSON.stringify(body, null, 2))})`);
        lines.push(
          `\treq, err := http.NewRequest("${e.method}", "${url}", bytes.NewReader(payload))`,
        );
      } else {
        lines.push(`\treq, err := http.NewRequest("${e.method}", "${url}", nil)`);
      }
      lines.push(`\tif err != nil {`, `\t\tlog.Fatal(err)`, `\t}`);
      lines.push(`\treq.Header.Set("X-API-Key", os.Getenv("RELAYAI_API_KEY"))`);
      if (hasBody) lines.push(`\treq.Header.Set("Content-Type", "application/json")`);
      if (e.idempotent) {
        lines.push(
          `\tidem := make([]byte, 16)`,
          `\tif _, err := rand.Read(idem); err != nil {`,
          `\t\tlog.Fatal(err)`,
          `\t}`,
          `\treq.Header.Set("Idempotency-Key", hex.EncodeToString(idem))`,
        );
      }
      lines.push(
        ``,
        `\tclient := &http.Client{Timeout: 30 * time.Second}`,
        `\tres, err := client.Do(req)`,
        `\tif err != nil {`,
        `\t\tlog.Fatal(err)`,
        `\t}`,
        `\tdefer res.Body.Close()`,
        `\tbody, err := io.ReadAll(res.Body)`,
        `\tif err != nil {`,
        `\t\tlog.Fatal(err)`,
        `\t}`,
        `\tif res.StatusCode >= 400 {`,
        `\t\tlog.Fatalf("RelayAI %d: %s", res.StatusCode, body)`,
        `\t}`,
        `\tvar data any`,
        `\tif err := json.Unmarshal(body, &data); err != nil {`,
        `\t\tlog.Fatal(err)`,
        `\t}`,
        `\tfmt.Println(data)`,
        `}`,
      );
      return lines.join("\n");
    }
  }
}

/** Every key path in a JSON value (arrays use their first item), to compare examples with real responses. */
export function shape(v: unknown, prefix = ""): string[] {
  if (Array.isArray(v)) return v.length ? shape(v[0], `${prefix}[]`) : [`${prefix}[]`];
  if (!isPlainObject(v)) return [];
  return Object.entries(v).flatMap(([k, x]) => {
    const p = prefix ? `${prefix}.${k}` : k;
    return [p, ...(k === "metadata" ? [] : shape(x, p))];
  });
}
