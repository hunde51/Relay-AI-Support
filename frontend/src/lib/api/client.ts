const BASE = import.meta.env.VITE_API_BASE_URL ?? "http://localhost:8000";
/** The API origin this portal talks to; the public /v1 API lives under it. */
export const API_BASE_URL: string = BASE;

export const WS_BASE = import.meta.env.VITE_WS_BASE_URL ?? "ws://localhost:8000";

export class ApiError extends Error {
  status: number;
  body: unknown;

  constructor(status: number, body: unknown) {
    super(`API request failed with status ${status}`);
    this.name = "ApiError";
    this.status = status;
    this.body = body;
  }
}

export function getApiErrorMessage(
  err: unknown,
  fallback = "Something went wrong. Please try again.",
): string {
  if (err instanceof ApiError) {
    const body = err.body as Record<string, unknown> | null;
    if (body && typeof body === "object") {
      if (typeof body.detail === "string") return body.detail;
      if (body.detail && typeof body.detail === "object") {
        const detailObj = body.detail as Record<string, unknown>;
        if (typeof detailObj.message === "string") return detailObj.message;
      }
      if (Array.isArray(body.detail) && body.detail.length > 0) {
        const first = body.detail[0] as Record<string, unknown>;
        if (typeof first?.msg === "string") return first.msg;
      }
      if (typeof body.error === "string") return body.error;
      if (typeof body.message === "string") return body.message;
    }
    return `Request failed (${err.status}).`;
  }
  if (err instanceof Error && err.message) {
    if (err.message.toLowerCase().includes("failed to fetch")) {
      return "Unable to reach the RelayAI server. Check your connection and try again.";
    }
    return err.message;
  }
  return fallback;
}

/**
 * Per-field messages from the API error envelope (``detail.field_errors``),
 * keyed by the request's field names. Empty when the error has none.
 */
export function getApiFieldErrors(err: unknown): Record<string, string> {
  if (!(err instanceof ApiError)) return {};
  const detail = (err.body as { detail?: unknown } | null)?.detail;
  if (!detail || typeof detail !== "object" || Array.isArray(detail)) return {};
  const fields = (detail as { field_errors?: unknown }).field_errors;
  if (!fields || typeof fields !== "object") return {};
  const out: Record<string, string> = {};
  for (const [key, value] of Object.entries(fields as Record<string, unknown>)) {
    if (typeof value === "string" && value) out[key] = value;
  }
  return out;
}

/** The ``detail.code`` of an API error envelope, if any. */
export function getApiErrorCode(err: unknown): string | undefined {
  if (!(err instanceof ApiError)) return undefined;
  const detail = (err.body as { detail?: unknown } | null)?.detail;
  if (detail && typeof detail === "object" && !Array.isArray(detail)) {
    const code = (detail as { code?: unknown }).code;
    if (typeof code === "string") return code;
  }
  return undefined;
}

// ── Portal session (short-lived access token + rotating refresh token) ──────

const TOKEN_KEY = "VITE_CURRENT_USER_TOKEN";
export const REFRESH_TOKEN_KEY = "VITE_CURRENT_USER_REFRESH_TOKEN";
/** Fired on window when the refresh token is rejected and the session is over. */
export const SESSION_ENDED_EVENT = "relayai:session-ended";
const SESSION_STORAGE_KEYS = [
  TOKEN_KEY,
  REFRESH_TOKEN_KEY,
  "VITE_CURRENT_USER_ID",
  "VITE_CURRENT_USER_ORG",
  "VITE_CURRENT_USER_ROLE",
];

/** The signed-in user's access token. Never read from build-time env: a token
 *  compiled into the bundle would be shipped to every visitor. */
function storedAccessToken(): string | null {
  if (typeof window === "undefined") return null;
  return localStorage.getItem(TOKEN_KEY);
}

export function clearStoredSession(): void {
  if (typeof window === "undefined") return;
  for (const key of SESSION_STORAGE_KEYS) localStorage.removeItem(key);
}

/**
 * What a refresh attempt achieved:
 * - ``token``: a new access token;
 * - ``ended``: the server rejected the session (or there is none) and it was cleared;
 * - ``unavailable``: the server could not answer now (throttled, down, offline).
 *   The session is kept; the caller gets this response instead of the old 401,
 *   so a blip never looks like "signed out".
 */
type RefreshOutcome =
  | { kind: "token"; token: string }
  | { kind: "ended" }
  | { kind: "unavailable"; response: Response };

let refreshInFlight: Promise<RefreshOutcome> | null = null;

/**
 * Exchange the stored refresh token for a new pair. Single-flight inside the
 * tab, and serialised across tabs with the Web Locks API so two tabs never
 * present the same refresh token (the server treats that as token theft).
 */
function refreshAccessToken(failedToken: string | null): Promise<RefreshOutcome> {
  if (typeof window === "undefined") return Promise.resolve({ kind: "ended" });
  if (refreshInFlight) return refreshInFlight;
  const run = () => performRefresh(failedToken);
  const locks = "locks" in navigator ? navigator.locks : undefined;
  // locks.request resolves with the callback's resolved value at runtime.
  const pending: Promise<RefreshOutcome> = locks
    ? (locks.request("relayai-auth-refresh", run) as unknown as Promise<RefreshOutcome>)
    : run();
  const flight = pending.finally(() => {
    refreshInFlight = null;
  });
  refreshInFlight = flight;
  return flight;
}

function endSession(): RefreshOutcome {
  clearStoredSession();
  window.dispatchEvent(new Event(SESSION_ENDED_EVENT));
  return { kind: "ended" };
}

async function performRefresh(failedToken: string | null): Promise<RefreshOutcome> {
  // Another tab may have refreshed while this one waited for the lock.
  const current = localStorage.getItem(TOKEN_KEY);
  if (current && current !== failedToken) return { kind: "token", token: current };
  const refreshToken = localStorage.getItem(REFRESH_TOKEN_KEY);
  if (!refreshToken) return endSession();

  // A network failure (offline) throws to the caller like any failed request.
  const response = await fetch(`${BASE}/auth/refresh`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ refresh_token: refreshToken }),
  });
  if (response.status === 401 || response.status === 403) return endSession();
  if (!response.ok) return { kind: "unavailable", response };
  const body = (await response.json()) as LoginResponse;
  localStorage.setItem(TOKEN_KEY, body.access_token);
  if (body.refresh_token) localStorage.setItem(REFRESH_TOKEN_KEY, body.refresh_token);
  return { kind: "token", token: body.access_token };
}

/** Sign-in style endpoints: a 401 there is an answer, not an expired token. */
function isAuthEndpoint(input: RequestInfo | URL): boolean {
  const url = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
  if (url.includes("/platform-admin/")) return url.includes("/auth/");
  // /auth/me and /auth/verify-email(/resend) are ordinary signed-in calls.
  return /\/auth\/(?!me(?:[/?#]|$)|verify-email)/.test(url);
}

/** fetch() with the portal bearer token, refreshing once on 401. */
export async function authFetch(input: RequestInfo | URL, init?: RequestInit): Promise<Response> {
  const send = (token: string | null) => {
    const headers = new Headers(init?.headers as HeadersInit);
    if (token) headers.set("Authorization", `Bearer ${token}`);
    return fetch(input, { ...(init ?? {}), headers });
  };
  const token = storedAccessToken();
  const response = await send(token);
  if (response.status !== 401 || !token || typeof window === "undefined" || isAuthEndpoint(input)) {
    return response;
  }
  const outcome = await refreshAccessToken(token);
  if (outcome.kind === "token") return send(outcome.token);
  if (outcome.kind === "unavailable") return outcome.response;
  return response;
}

/** Best-effort server-side logout; reads the stored tokens synchronously. */
async function revokeStoredSession(allSessions = false): Promise<void> {
  if (typeof window === "undefined") return;
  const token = localStorage.getItem(TOKEN_KEY);
  const refreshToken = localStorage.getItem(REFRESH_TOKEN_KEY);
  if (!token && !refreshToken) return;
  const headers: Record<string, string> = { "Content-Type": "application/json" };
  if (token) headers["Authorization"] = `Bearer ${token}`;
  try {
    await fetch(`${BASE}/auth/logout`, {
      method: "POST",
      headers,
      body: JSON.stringify({ refresh_token: refreshToken ?? undefined, all_sessions: allSessions }),
      keepalive: true,
    });
  } catch {
    // Local sign-out proceeds regardless; the refresh session expires on its own.
  }
}

async function request<T>(input: RequestInfo | URL, init?: RequestInit): Promise<T> {
  const response = await authFetch(input, init);
  const body = await response.json().catch(() => null);
  if (!response.ok) throw new ApiError(response.status, body);
  return body as T;
}

export type TicketStatus = "open" | "in_progress" | "waiting_on_customer" | "resolved" | "closed";
export type TicketPriority = "low" | "medium" | "high" | "critical";
export type TicketCategory = "billing" | "technical" | "general" | "account";

export type ApiTicket = {
  id: string;
  title: string;
  message: string;
  status: TicketStatus;
  priority: TicketPriority;
  category: TicketCategory;
  source: string;
  sentiment: string | null;
  summary: string | null;
  organization_id: string | null;
  customer_id: string | null;
  assignee_id: string | null;
  sla_due_at: string | null;
  first_response_at: string | null;
  resolved_at: string | null;
  closed_at: string | null;
  created_at: string;
  updated_at: string;
  environment?: "test" | "production";
  /** Computed by the API (doc 14): past sla_due_at while not resolved/closed. */
  sla_breached?: boolean;
  /** Seconds until sla_due_at (negative when breached); null once resolved/closed. */
  sla_remaining_seconds?: number | null;
};

export type TicketAssignee = {
  id: string;
  name: string;
  email: string;
  role: "admin" | "developer";
};

export type PaginatedTickets = {
  items: ApiTicket[];
  total: number;
  page: number;
  page_size: number;
  pages: number;
};

export type TicketCreate = {
  title: string;
  message: string;
  priority?: TicketPriority;
  category?: TicketCategory;
};

export type TicketUpdate = {
  status?: TicketStatus;
  priority?: TicketPriority;
  category?: TicketCategory;
};

export type ApiMessage = {
  id: string;
  ticket_id: string;
  sender_type: string;
  sender_user_id: string | null;
  sender_customer_id: string | null;
  body: string;
  is_internal: boolean;
  /** Email tickets only: "sent" | "failed"; null when nothing was emailed. */
  delivery_status?: "sent" | "failed" | null;
  created_at: string;
  updated_at: string;
};

export type ApiEvent = {
  id: string;
  ticket_id: string;
  actor_type: string;
  actor_user_id: string | null;
  event_type: string;
  old_value: string | null;
  new_value: string | null;
  metadata?: Record<string, unknown> | null;
  created_at: string;
};

export type DashboardSummary = {
  total_tickets: number;
  open_tickets: number;
  in_progress_tickets: number;
  resolved_today: number;
  avg_first_response_minutes: number | null;
  auto_resolution_rate?: number;
};

export type ApiKnowledgeSource = {
  id: string;
  name: string;
  source_type: string;
  status: string;
  created_at: string;
};

export type ApiKnowledgeChunk = {
  id: string;
  version_id?: string;
  chunk_index: string;
  content: string;
  token_count: string | null;
  content_hash: string;
  created_at: string;
};

/** Document lifecycle (doc 13). */
export type KnowledgeDocumentStatus =
  | "pending"
  | "processing"
  | "ingested"
  | "empty_content"
  | "failed"
  | "deleting"
  | "deleted";

export type ApiKnowledgeVersion = {
  id: string;
  version_number: number;
  status: string;
  is_active: boolean;
  original_filename: string | null;
  content_type: string;
  file_size_bytes: number | null;
  chunk_count: number | null;
  error_code: string | null;
  error_message: string | null;
  created_at: string;
  published_at: string | null;
  superseded_at: string | null;
  retain_until: string | null;
  file_available: boolean;
};

export type ApiKnowledgeJob = {
  id: string;
  document_id: string;
  version_id: string;
  kind: "ingest" | "reindex";
  status: "queued" | "processing" | "completed" | "failed" | "canceled";
  chunks_created: number | null;
  error_code: string | null;
  error: string | null;
  attempts: number;
  auto_retries: number;
  next_retry_at: string | null;
  cancel_requested: boolean;
  started_at: string | null;
  completed_at: string | null;
  created_at: string;
};

export type ApiKnowledgeDocument = {
  id: string;
  title: string;
  content_type: string;
  status: KnowledgeDocumentStatus;
  file_size_bytes: number | null;
  error_code: string | null;
  error_message: string | null;
  source_id: string | null;
  environment: "test" | "production";
  active_version_id: string | null;
  latest_version: ApiKnowledgeVersion | null;
  created_at: string;
  updated_at: string;
};

export type ApiKnowledgeSearchResult = {
  chunk_id: string;
  document_id: string;
  version_id: string;
  version_number: number;
  title: string;
  source: string;
  content: string;
  score: number;
};

export type WorkspaceSettings = {
  id: string;
  name: string;
  plan: string;
  region: string;
};

export type AIProposalType =
  | "internal_note"
  | "escalation"
  | "clarifying_question"
  | "customer_reply";

export type AITriggerChannel = "widget" | "api" | "email";

export type AISettings = {
  ai_enabled: boolean;
  auto_resolve_enabled: boolean;
  human_approval_threshold: string;
  auto_allowed_types: AIProposalType[];
  /** Channels whose tickets start an AI run on their own. */
  auto_trigger_channels: AITriggerChannel[];
  /** False while automatic actions are switched off for the whole platform. */
  auto_execution_available: boolean;
};

export type NotificationSettings = {
  email_digest_enabled: boolean;
  slack_alerts_enabled: boolean;
  sms_incidents_enabled: boolean;
};

export type RecentActivity = {
  event_id: string;
  ticket_id: string;
  ticket_title: string;
  event_type: string;
  actor_type: string;
  old_value: string | null;
  new_value: string | null;
  created_at: string;
};

export type ApiKeyStatus = "active" | "expired" | "revoked" | "rotation_pending" | "rotated";

export type ApiKey = {
  id: string;
  name: string;
  key_prefix: string;
  /** Non-secret display form, e.g. relayai_live_ab12cd34_•••• */
  masked_key?: string;
  scopes: string[];
  environment: string;
  description: string | null;
  /** Computed by the backend; the single source for the badge. */
  status?: ApiKeyStatus;
  is_active: boolean;
  last_used_at: string | null;
  expires_at: string | null;
  revoked_at: string | null;
  rotation_deadline?: string | null;
  replaced_by_key_id?: string | null;
  rotated_from_key_id?: string | null;
  created_by_user_id?: string | null;
  created_by_name?: string | null;
  created_at: string;
};

export type ApiKeyWithSecret = ApiKey & { key: string };

export type WebhookEndpointStatus = "active" | "paused" | "disabled" | "deleted";
export type WebhookEnvironment = "production" | "test" | "all";

export type WebhookEndpoint = {
  id: string;
  url: string;
  events: string[];
  is_active: boolean;
  created_at: string;
  status?: WebhookEndpointStatus;
  environment?: WebhookEnvironment;
  description?: string | null;
  consecutive_failures?: number;
  last_delivery_at?: string | null;
  last_success_at?: string | null;
  disabled_at?: string | null;
  secret_rotated_at?: string | null;
  previous_secret_expires_at?: string | null;
  updated_at?: string | null;
};

export type WebhookEndpointInput = {
  url: string;
  events: string[];
  description?: string | null;
  environment?: WebhookEnvironment;
};

export type WebhookEndpointWithSecret = WebhookEndpoint & { secret: string };

export type CustomerStatus = "active" | "archived" | "merged" | "erased";

export type ApiCustomer = {
  id: string;
  name: string;
  email: string;
  company: string | null;
  external_id: string | null;
  metadata: Record<string, unknown> | null;
  organization_id: string;
  environment: "test" | "production";
  status: CustomerStatus;
  /** Set when status is "merged": the customer this record now lives in. */
  merged_into_id: string | null;
  archived_at: string | null;
  erased_at: string | null;
  ticket_count: number;
  last_ticket_at: string | null;
  created_at: string;
  updated_at: string;
};

export type ApiCustomerTicket = {
  id: string;
  title: string;
  status: string;
  priority: string;
  category: string;
  environment?: string;
  created_at: string;
};

/** Paginated list shape shared by /customers, /customers/{id}/tickets and /timeline (doc 15). */
export type Paginated<T> = {
  items: T[];
  total: number;
  page: number;
  page_size: number;
  pages: number;
};

export type CustomerListParams = {
  search?: string;
  status?: CustomerStatus | "all";
  environment?: "test" | "production";
  sort?: "created_at_desc" | "created_at_asc" | "name_asc";
  page?: number;
  page_size?: number;
};

export type WebhookDeliveryStatus =
  | "pending"
  | "delivering"
  | "retrying"
  | "delivered"
  | "failed"
  | "canceled";

export type WebhookDelivery = {
  id: string;
  endpoint_id: string;
  event_type: string;
  status: string;
  attempts: number;
  response_status: number | null;
  created_at: string;
  event_id?: string;
  max_attempts?: number;
  error_code?: string | null;
  next_attempt_at?: string | null;
  last_attempt_at?: string | null;
  completed_at?: string | null;
};

export type WebhookDeliveryAttempt = {
  attempt: number;
  started_at: string | null;
  duration_ms: number | null;
  response_status: number | null;
  error_code: string | null;
  response_excerpt: string | null;
};

export type WebhookDeliveryDetail = WebhookDelivery & {
  payload: Record<string, unknown>;
  response_body: string | null;
  endpoint_status: WebhookEndpointStatus;
  attempt_history: WebhookDeliveryAttempt[];
};

export type WebhookDeliveryPage = {
  items: WebhookDelivery[];
  total: number;
  page: number;
  page_size: number;
  pages: number;
};

export type WebhookDeliveryFilters = {
  page?: number;
  page_size?: number;
  endpoint_id?: string;
  status?: WebhookDeliveryStatus;
  event_type?: string;
  created_from?: string;
  created_to?: string;
};

export type WidgetKey = {
  id: string;
  name: string;
  key_prefix: string;
  allowed_origins: string[] | null;
  is_active: boolean;
  last_used_at: string | null;
  created_at: string;
};

export type WidgetKeyWithSecret = WidgetKey & { key: string };

// Doc 18: email delivery state of an invitation.
export type InvitationEmailStatus = "pending_send" | "sent" | "failed" | "not_configured";

export type Invitation = {
  id: string;
  email: string;
  role: string;
  status: string;
  expires_at: string;
  created_at: string;
  invited_by_user_id?: string | null;
  email_status: InvitationEmailStatus;
  email_last_sent_at: string | null;
  email_send_count: number;
  email_last_error_code: string | null;
  revoked_at: string | null;
  accepted_at: string | null;
  accepted_user_id: string | null;
};

export type InvitationLink = { invitation: Invitation; url: string; expires_at: string };

export type TeamMember = {
  id: string;
  name: string;
  email: string;
  role: string;
  status: "active" | "deactivated" | "removed";
  is_active: boolean;
  is_owner: boolean;
  created_at: string;
  last_login_at: string | null;
};

export type Paged<T> = {
  items: T[];
  total: number;
  page: number;
  page_size: number;
  pages: number;
};

export type MemberListParams = {
  page?: number;
  page_size?: number;
  status?: "all" | "active" | "deactivated";
  role?: string;
  search?: string;
  sort?: "created_at_asc" | "name_asc";
};

export type InvitationListParams = { page?: number; page_size?: number; status?: string[] };

export type MemberChange = TeamMember & {
  api_keys_created_by_member: string[];
  require_password_reset?: boolean;
  notification_email_sent?: boolean;
};

export type CurrentOrganization = {
  id: string;
  name: string;
  slug: string;
  status: string;
  plan: string;
  region: string;
  owner_user_id: string | null;
  is_owner: boolean;
  closure_requested_at: string | null;
  created_at: string;
  /** Doc 20: what RelayAI tells the company while suspended or closing. */
  customer_message?: string | null;
  closure_scheduled_for?: string | null;
  /** True when the owner of a suspended/closing company only has the status/export view. */
  restricted?: boolean;
};

export type OrganizationExport = {
  id: string;
  status: "queued" | "running" | "ready" | "failed" | "expired";
  size_bytes: number | null;
  counts: Record<string, number> | null;
  error_code: string | null;
  created_at: string | null;
  completed_at: string | null;
  expires_at: string | null;
  download_url: string | null;
};

export type LimitKey =
  | "monthly_ticket_limit"
  | "api_rate_limit"
  | "max_knowledge_docs"
  | "monthly_api_request_limit"
  | "monthly_ai_run_limit"
  | "max_members";
export type LimitMap = Record<LimitKey, number | null>;

export type SeatUsage = {
  members: number;
  pending_invitations: number;
  used: number;
  limit: number | null;
};

export type PlanSettings = {
  plan: string;
  plan_assignable: boolean;
  limits: LimitMap; // effective = min(entitlement, company cap)
  entitlements: LimitMap; // plan defaults + platform overrides
  self_limits: Partial<Record<LimitKey, number>>; // company caps (owner)
  seats: SeatUsage;
  usage_vs_limits?: {
    usage: Record<string, number>;
    limits: Record<string, number | null>;
    remaining: Record<string, number | null>;
  };
};

export type InviteValidateResponse = {
  valid: boolean;
  email?: string;
  organization_name?: string;
  role?: string;
  expires_at?: string;
  message?: string;
};

export type InviteAcceptResponse = {
  access_token: string;
  token_type: string;
  user_id: string;
  organization_id: string;
  role: string;
  refresh_token?: string;
  expires_in?: number;
};

export type ApiRequestLog = {
  id: string;
  api_key_id: string | null;
  request_id: string;
  method: string;
  path: string;
  status_code: number;
  latency_ms: number;
  error_code: string | null;
  environment: string | null;
  /** Doc 16: production key, status not 5xx and not 429. */
  billable?: boolean;
  created_at: string;
};

// ── Usage (doc 16) ──────────────────────────────────────────────────────────
// Counts are production (billable) totals for a UTC calendar month. Cost fields are
// null for roles without the cost permission (costs_visible = false).

export type UsageTestTotals = {
  tickets_created: number;
  ai_runs_executed: number;
  llm_prompt_tokens: number;
  llm_completion_tokens: number;
  api_requests: number;
  billed: false;
};

export type UsageSummaryData = {
  period: string;
  tickets_created: number;
  ai_runs_executed: number;
  llm_prompt_tokens: number;
  llm_completion_tokens: number;
  llm_total_tokens: number;
  llm_cost_usd: number | null;
  api_requests: number;
  knowledge_chunks: number;
  active_users: number;
  currency: string;
  costs_visible: boolean;
  unpriced_runs: number;
  closed: boolean;
  test_environment: UsageTestTotals;
};

export type UsageHistoryRow = {
  period: string;
  tickets_created: number;
  ai_runs_executed: number;
  llm_prompt_tokens: number;
  llm_completion_tokens: number;
  llm_total_tokens: number;
  llm_cost_usd: number | null;
  api_requests: number;
  closed: boolean;
};

export type AiCostRow = {
  period: string;
  model: string;
  runs: number;
  prompt_tokens: number;
  completion_tokens: number;
  cost_usd: number;
  unpriced_runs: number;
  currency: string;
};

export type UsageLimitItem = {
  metric: "tickets" | "api_requests" | "api_rate_limit" | "knowledge_docs" | "ai_runs" | "seats";
  limit_key: LimitKey;
  used: number | null;
  /** Effective limit = min(entitlement, company cap); null = unlimited. */
  limit: number | null;
  remaining: number | null;
  /** Plan default + platform override (doc 18). */
  entitlement: number | null;
  /** The owner's own cap, when set. */
  cap: number | null;
  unit:
    | "tickets_per_month"
    | "requests_per_month"
    | "requests_per_minute"
    | "documents"
    | "runs_per_month"
    | "seats";
  percent: number | null;
  /** ok < 80 % ≤ warning < 100 % ≤ reached (doc 19). */
  state: "ok" | "warning" | "reached" | "over" | "unlimited" | "n/a";
  /** Tickets only: widget and email may reach this (limit + 10 %). */
  inbound_soft_limit?: number | null;
};

export type CountingRule = { metric: string; rule: string };

export type UsageLimits = {
  period: string;
  plan: string;
  usage: Record<string, number>;
  limits: {
    monthly_ticket_limit: number | null;
    /** Requests per MINUTE (rate limit), not a monthly quota. */
    api_rate_limit: number | null;
    max_knowledge_docs: number | null;
    /** Billable /v1 requests per calendar month; null = unlimited. */
    monthly_api_request_limit: number | null;
    monthly_ai_run_limit: number | null;
    max_members: number | null;
  };
  remaining: Record<string, number | null>;
  items: UsageLimitItem[];
  /** Inbound emails kept but not turned into tickets because of the ticket limit. */
  blocked_emails: number;
  counting_rules: CountingRule[];
};

export type SubscriptionStatus =
  | "trialing"
  | "active"
  | "past_due"
  | "unpaid"
  | "canceled"
  | "incomplete"
  | "incomplete_expired"
  | "paused";

/** GET /billing (doc 19): readable by every member; writes are owner-only and Stripe mode only. */
export type BillingInfo = {
  billing_mode: "manual" | "stripe";
  plan: string;
  billing_source: "manual" | "stripe";
  subscription_status: SubscriptionStatus | null;
  current_period_end: string | null;
  trial_end: string | null;
  grace_until: string | null;
  stripe_customer_linked: boolean;
  can_manage: boolean;
  purchasable_plans: string[];
  contact: { email: string | null; url: string; message: string } | null;
};

/** Billing periods are UTC calendar months, YYYY-MM, not in the future. */
export const PERIOD_PATTERN = /^\d{4}-(0[1-9]|1[0-2])$/;

export function currentPeriod(now: Date = new Date()): string {
  return `${now.getUTCFullYear()}-${String(now.getUTCMonth() + 1).padStart(2, "0")}`;
}

export function isValidPeriod(period: string, now: Date = new Date()): boolean {
  return PERIOD_PATTERN.test(period) && period <= currentPeriod(now);
}

export type ApiRequestLogPage = {
  items: ApiRequestLog[];
  total: number;
  page: number;
  page_size: number;
  pages: number;
};

export type ApiRequestSummary = {
  days: number;
  total_requests: number;
  success_count: number;
  error_count: number;
  error_4xx: number;
  error_5xx: number;
  avg_latency_ms: number | null;
  top_routes: { method: string; path: string; count: number }[];
};

export type SignupRequest = {
  org_name: string;
  admin_email: string;
  admin_name: string;
  password: string;
};

export type SignupResponse = {
  organization_id: string;
  user_id: string;
  access_token: string;
  token_type: string;
  role?: string;
  refresh_token?: string;
  expires_in?: number;
  email_verified?: boolean;
  verification_email_sent?: boolean;
  /** True when the user must enter the emailed code before using the portal. */
  email_verification_required?: boolean;
};

/** Signup accepted; the account is created only once the emailed code is entered. */
export type SignupPending = {
  status: "verification_required";
  signup_token: string;
  email: string;
  code_expires_in_minutes: number;
  verification_email_sent: boolean;
};

export function isSignupPending(res: SignupResponse | SignupPending): res is SignupPending {
  return (res as SignupPending).status === "verification_required";
}

export type DashboardPeriod = 7 | 30 | 90;

export type PlanMeter = {
  metric: "tickets" | "ai_runs" | "api_requests" | "knowledge_docs" | "seats";
  used: number | null;
  limit: number | null;
  percent: number | null;
  state: "ok" | "warning" | "reached" | "over" | string;
};

export type PortalNotification = {
  id: string;
  user_id: string | null;
  type: string;
  title: string;
  body: string | null;
  read_at: string | null;
  created_at: string;
};

export type ActivityItem = {
  id: string;
  kind: string;
  title: string;
  detail: string | null;
  actor: string | null;
  /** In-app path, e.g. "/api-keys" or "/tickets/TCK-…". */
  link: string | null;
  created_at: string;
};

/**
 * GET /dashboard/overview. Tickets and API counts are production-only; API counts are
 * billable requests (the plan meter's rule). ``api`` (error rate, latency) is null for non-admins.
 */
export type DashboardOverview = {
  period: { days: DashboardPeriod; start: string; end: string };
  company: {
    name: string;
    status: "active" | "suspended" | string;
    closure_requested: boolean;
    active_since: string | null;
    suspended_at: string | null;
  };
  usage: {
    month_requests: number;
    /** Month to date vs the same stretch of last month (0.25 = +25%); null when last month had none. */
    month_change: number | null;
    requests: number;
    test_requests: number;
    daily: { day: string; requests: number }[];
    features: { key: string; label: string; requests: number }[];
  };
  knowledge: { total: number; ingested: number; processing: number; failed: number; chunks: number };
  onboarding: {
    api_key: boolean;
    knowledge_uploaded: boolean;
    ai_enabled: boolean;
    rag_ready: boolean;
    first_request: boolean;
  };
  workflow: {
    documents: number;
    processing: number;
    failed: number;
    chunks: number;
    searches: number;
    ai_runs: number;
    ai_running: number;
    ai_failed: number;
    responses: number;
  };
  tickets: {
    created: number;
    created_previous: number;
    resolved: number;
    resolved_previous: number;
    backlog: { open: number; in_progress: number; waiting_on_customer: number; total: number };
    unassigned: number;
    urgent: number;
    overdue: number;
    first_response_minutes: number | null;
    first_response_minutes_previous: number | null;
    resolution_minutes: number | null;
    volume: { day: string; created: number; resolved: number }[];
  };
  ai: {
    runs: number;
    completed: number;
    failed: number;
    resolved_by_ai: number;
    resolution_rate: number | null;
    pending_approvals: number;
  };
  api: {
    requests: number;
    client_errors: number;
    server_errors: number;
    error_rate: number | null;
    avg_latency_ms: number | null;
  } | null;
  attention: {
    knowledge_failed: number;
    knowledge_processing: number;
    webhooks_disabled: number;
    webhook_deliveries_failed: number;
    api_keys_expiring: number;
  };
  plan: { name: string; period: string; meters: PlanMeter[] };
  team: { members: number; pending_invitations: number; used: number; limit: number | null };
  recent_activity: ActivityItem[];
};

export type CurrentUser = {
  user_id: string;
  organization_id: string;
  organization_name: string;
  name: string;
  email: string;
  role: string;
  is_owner: boolean;
  email_verified: boolean;
  /** False when the server does not hold unverified users back (no email provider in dev). */
  email_verification_required: boolean;
};

export type LoginRequest = {
  email: string;
  password: string;
};

export type LoginResponse = {
  access_token: string;
  token_type: string;
  user_id: string;
  organization_id: string;
  role: string;
  refresh_token?: string;
  expires_in?: number;
};

export const api = {
  auth: {
    signup: (data: SignupRequest): Promise<SignupResponse | SignupPending> =>
      request<SignupResponse | SignupPending>(`${BASE}/organizations`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(data),
      }),
    login: (data: LoginRequest): Promise<LoginResponse> =>
      request<LoginResponse>(`${BASE}/auth/login`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(data),
      }),
    forgotPassword: (data: { email: string }): Promise<{ message: string }> =>
      request<{ message: string }>(`${BASE}/auth/forgot-password`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(data),
      }),
    validateResetToken: (token: string): Promise<{ valid: boolean; message: string }> =>
      request<{ valid: boolean; message: string }>(
        `${BASE}/auth/reset-password/validate?token=${encodeURIComponent(token)}`,
      ),
    resetPassword: (data: { token: string; new_password: string }): Promise<{ message: string }> =>
      request<{ message: string }>(`${BASE}/auth/reset-password`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(data),
      }),
    logout: (allSessions = false): Promise<void> => revokeStoredSession(allSessions),
    completeSignup: (data: { signup_token: string; code: string }): Promise<SignupResponse> =>
      request<SignupResponse>(`${BASE}/auth/signup/verify`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(data),
      }),
    resendSignupCode: (signupToken: string): Promise<{ message: string; sent: boolean }> =>
      request<{ message: string; sent: boolean }>(`${BASE}/auth/signup/resend`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ signup_token: signupToken }),
      }),
    me: (): Promise<CurrentUser> => request<CurrentUser>(`${BASE}/auth/me`),
    verifyEmail: (code: string): Promise<{ message: string; email_verified: boolean }> =>
      request<{ message: string; email_verified: boolean }>(`${BASE}/auth/verify-email`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ code }),
      }),
    resendVerification: (): Promise<{ message: string; email_verified: boolean; sent: boolean }> =>
      request<{ message: string; email_verified: boolean; sent: boolean }>(
        `${BASE}/auth/verify-email/resend`,
        { method: "POST" },
      ),
  },

  tickets: {
    list: (params?: {
      status?: TicketStatus;
      priority?: TicketPriority;
      category?: TicketCategory;
      search?: string;
      page?: number;
      page_size?: number;
      environment?: "test" | "production";
    }): Promise<PaginatedTickets> => {
      const q = new URLSearchParams();
      if (params?.environment) q.set("environment", params.environment);
      if (params?.status) q.set("status", params.status);
      if (params?.priority) q.set("priority", params.priority);
      if (params?.category) q.set("category", params.category);
      if (params?.search) q.set("search", params.search);
      if (params?.page) q.set("page", String(params.page));
      if (params?.page_size) q.set("page_size", String(params.page_size));
      const qs = q.toString();
      return request<PaginatedTickets>(`${BASE}/tickets${qs ? `?${qs}` : ""}`);
    },

    get: (id: string): Promise<ApiTicket> => request<ApiTicket>(`${BASE}/tickets/${id}`),

    create: (data: TicketCreate): Promise<ApiTicket> =>
      request<ApiTicket>(`${BASE}/tickets`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(data),
      }),

    update: (id: string, data: TicketUpdate): Promise<ApiTicket> =>
      request<ApiTicket>(`${BASE}/tickets/${id}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(data),
      }),

    resolve: (id: string): Promise<ApiTicket> =>
      request<ApiTicket>(`${BASE}/tickets/${id}/resolve`, { method: "POST" }),

    escalate: (id: string): Promise<ApiTicket> =>
      request<ApiTicket>(`${BASE}/tickets/${id}/escalate`, { method: "POST" }),

    messages: (id: string): Promise<ApiMessage[]> =>
      request<ApiMessage[]>(`${BASE}/tickets/${id}/messages`),

    // The sender is always the signed-in member (doc 14); sender_type is not sent.
    addMessage: (id: string, data: { body: string; is_internal?: boolean }): Promise<ApiMessage> =>
      request<ApiMessage>(`${BASE}/tickets/${id}/messages`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(data),
      }),

    timeline: (id: string): Promise<ApiEvent[]> =>
      request<ApiEvent[]>(`${BASE}/tickets/${id}/timeline`),

    close: (id: string): Promise<ApiTicket> =>
      request<ApiTicket>(`${BASE}/tickets/${id}/close`, { method: "POST" }),

    reopen: (id: string): Promise<ApiTicket> =>
      request<ApiTicket>(`${BASE}/tickets/${id}/reopen`, { method: "POST" }),

    /** null unassigns. */
    assign: (id: string, assigneeId: string | null): Promise<ApiTicket> =>
      request<ApiTicket>(`${BASE}/tickets/${id}/assign`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ assignee_id: assigneeId }),
      }),

    /** Active admins and developers of the organization. */
    assignees: (): Promise<TicketAssignee[]> =>
      request<TicketAssignee[]>(`${BASE}/tickets/assignees`),
  },

  dashboard: {
    overview: (days: DashboardPeriod): Promise<DashboardOverview> =>
      request<DashboardOverview>(`${BASE}/dashboard/overview?days=${days}`),
    summary: (): Promise<DashboardSummary> =>
      request<DashboardSummary>(`${BASE}/dashboard/summary`),
    recentActivity: (): Promise<RecentActivity[]> =>
      request<RecentActivity[]>(`${BASE}/dashboard/recent-activity`),
    ticketVolume: () =>
      request<{ day: string; count: number }[]>(`${BASE}/dashboard/ticket-volume`),
  },

  notifications: {
    list: (): Promise<PortalNotification[]> =>
      request<PortalNotification[]>(`${BASE}/notifications`),
    markRead: (id: string): Promise<PortalNotification> =>
      request<PortalNotification>(`${BASE}/notifications/${encodeURIComponent(id)}/read`, {
        method: "POST",
      }),
  },

  analytics: {
    categories: () =>
      request<{ category: string; count: number }[]>(`${BASE}/analytics/categories`),
    resolutionTrend: () =>
      request<{ day: string; count: number }[]>(`${BASE}/analytics/resolution-trend`),
    autoResolutionRate: () =>
      request<{ total_ai_runs: number; auto_resolved: number; rate: number }>(
        `${BASE}/analytics/auto-resolution-rate`,
      ),
    peakHours: () => request<{ hour: number; count: number }[]>(`${BASE}/analytics/peak-hours`),
    slaPerformance: () =>
      request<{ total_with_sla: number; met: number; breached: number }>(
        `${BASE}/analytics/sla-performance`,
      ),
    agentPerformance: () =>
      request<{ decision: string; count: number }[]>(`${BASE}/analytics/agent-performance`),
  },

  knowledge: {
    sources: () => request<ApiKnowledgeSource[]>(`${BASE}/knowledge/sources`),
    documents: () => request<ApiKnowledgeDocument[]>(`${BASE}/knowledge/documents`),
    chunks: (documentId: string) =>
      request<ApiKnowledgeChunk[]>(`${BASE}/knowledge/documents/${documentId}/chunks`),
    search: (query: string, top_k = 4) =>
      request<{ query: string; results: ApiKnowledgeSearchResult[] }>(`${BASE}/knowledge/search`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ query, top_k }),
      }),
    ingest: (documentId: string) =>
      request(`${BASE}/knowledge/documents/${documentId}/ingest`, { method: "POST" }),
    reindex: (documentId: string) =>
      request(`${BASE}/knowledge/documents/${documentId}/reindex`, { method: "POST" }),
    retry: (documentId: string) =>
      request(`${BASE}/knowledge/documents/${documentId}/retry`, { method: "POST" }),
    cancelJob: (documentId: string, jobId: string) =>
      request<ApiKnowledgeJob>(`${BASE}/knowledge/documents/${documentId}/jobs/${jobId}/cancel`, {
        method: "POST",
      }),
    jobs: (documentId: string) =>
      request<ApiKnowledgeJob[]>(`${BASE}/knowledge/documents/${documentId}/jobs`),
    versions: (documentId: string) =>
      request<ApiKnowledgeVersion[]>(`${BASE}/knowledge/documents/${documentId}/versions`),
    /** 204 when everything is removed; 202 while cleanup is still being retried. */
    remove: (documentId: string) =>
      request<{ status?: string; message?: string } | null>(
        `${BASE}/knowledge/documents/${documentId}`,
        { method: "DELETE" },
      ),
    /** Upload a new version; the current version stays searchable until it is ready. */
    replace: (documentId: string, file: File) => {
      const form = new FormData();
      form.append("file", file);
      return request<{
        document: ApiKnowledgeDocument;
        version: ApiKnowledgeVersion;
        job: ApiKnowledgeJob | null;
      }>(`${BASE}/knowledge/documents/${documentId}/versions`, { method: "POST", body: form });
    },
  },

  settings: {
    workspace: (): Promise<WorkspaceSettings> =>
      request<WorkspaceSettings>(`${BASE}/settings/workspace`),
    patchWorkspace: (data: Partial<WorkspaceSettings>): Promise<WorkspaceSettings> =>
      request<WorkspaceSettings>(`${BASE}/settings/workspace`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(data),
      }),
    ai: (): Promise<AISettings> => request<AISettings>(`${BASE}/settings/ai`),
    patchAI: (data: Partial<AISettings>): Promise<AISettings> =>
      request<AISettings>(`${BASE}/settings/ai`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(data),
      }),
    notifications: (): Promise<NotificationSettings> =>
      request<NotificationSettings>(`${BASE}/settings/notifications`),
    patchNotifications: (data: Partial<NotificationSettings>): Promise<NotificationSettings> =>
      request<NotificationSettings>(`${BASE}/settings/notifications`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(data),
      }),
    plan: (): Promise<PlanSettings> => request(`${BASE}/settings/plan`),
    // Company caps (owner only); null removes a cap. Never above the entitlement (doc 18).
    patchPlan: (data: Partial<Record<LimitKey, number | null>>): Promise<PlanSettings> =>
      request(`${BASE}/settings/plan`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(data),
      }),
  },

  billing: {
    get: (): Promise<BillingInfo> => request(`${BASE}/billing`),
    // Owner only, Stripe mode only: each returns a Stripe-hosted URL to open.
    checkout: (plan: string): Promise<{ url: string }> =>
      request(`${BASE}/billing/checkout`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ plan }),
      }),
    portal: (): Promise<{ url: string }> => request(`${BASE}/billing/portal`, { method: "POST" }),
  },

  ai: {
    run: (ticketId: string) => request(`${BASE}/ai/tickets/${ticketId}/run`, { method: "POST" }),
    runs: (ticketId: string) => request<unknown[]>(`${BASE}/ai/tickets/${ticketId}/runs`),
    steps: (runId: string) => request<unknown[]>(`${BASE}/ai/runs/${runId}/steps`),
    suggestedActions: (ticketId: string) =>
      request<unknown[]>(`${BASE}/ai/tickets/${ticketId}/suggested-actions`),
    approve: (actionId: string, actorUserId?: string) =>
      request(`${BASE}/ai/actions/${actionId}/approve`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          actor_user_id: actorUserId ?? import.meta.env.VITE_CURRENT_USER_ID ?? null,
        }),
      }),
    reject: (actionId: string, actorUserId?: string) =>
      request(`${BASE}/ai/actions/${actionId}/reject`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          actor_user_id: actorUserId ?? import.meta.env.VITE_CURRENT_USER_ID ?? null,
        }),
      }),
    executeAction: (actionId: string, executorUserId?: string) =>
      request(`${BASE}/ai/actions/${actionId}/execute`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          executor_user_id: executorUserId ?? import.meta.env.VITE_CURRENT_USER_ID ?? null,
        }),
      }),
    audits: (ticketId: string) => request(`${BASE}/ai/tickets/${ticketId}/audits`),
  },

  customers: {
    /** Paginated (doc 15): defaults to active production customers, 25 per page. */
    list: (params: CustomerListParams = {}): Promise<Paginated<ApiCustomer>> => {
      const q = new URLSearchParams();
      if (params.search) q.set("search", params.search);
      if (params.status) q.set("status", params.status);
      if (params.environment) q.set("environment", params.environment);
      if (params.sort) q.set("sort", params.sort);
      if (params.page) q.set("page", String(params.page));
      if (params.page_size) q.set("page_size", String(params.page_size));
      const qs = q.toString();
      return request<Paginated<ApiCustomer>>(`${BASE}/customers${qs ? `?${qs}` : ""}`);
    },
    get: (id: string): Promise<ApiCustomer> => request<ApiCustomer>(`${BASE}/customers/${id}`),
    getTickets: (id: string, page = 1, pageSize = 25): Promise<Paginated<ApiCustomerTicket>> =>
      request<Paginated<ApiCustomerTicket>>(
        `${BASE}/customers/${id}/tickets?page=${page}&page_size=${pageSize}`,
      ),
    getTimeline: (id: string, page = 1, pageSize = 50): Promise<Paginated<RecentActivity>> =>
      request<Paginated<RecentActivity>>(
        `${BASE}/customers/${id}/timeline?page=${page}&page_size=${pageSize}`,
      ),
    archive: (id: string): Promise<ApiCustomer> =>
      request<ApiCustomer>(`${BASE}/customers/${id}/archive`, { method: "POST" }),
    unarchive: (id: string): Promise<ApiCustomer> =>
      request<ApiCustomer>(`${BASE}/customers/${id}/unarchive`, { method: "POST" }),
  },

  apiKeys: {
    list: (): Promise<ApiKey[]> => request<ApiKey[]>(`${BASE}/api-keys`),
    create: (data: {
      name: string;
      scopes?: string[];
      environment?: string;
      description?: string;
      expires_in_days?: number;
    }): Promise<ApiKeyWithSecret> =>
      request<ApiKeyWithSecret>(`${BASE}/api-keys`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(data),
      }),
    revoke: (id: string): Promise<void> =>
      request<void>(`${BASE}/api-keys/${id}`, { method: "DELETE" }),
    rotate: (id: string): Promise<ApiKeyWithSecret> =>
      request<ApiKeyWithSecret>(`${BASE}/api-keys/${id}/rotate`, { method: "POST" }),
  },

  webhooks: {
    events: (): Promise<{ events: string[]; api_version: string }> =>
      request<{ events: string[]; api_version: string }>(`${BASE}/webhooks/events`),
    listEndpoints: (): Promise<WebhookEndpoint[]> =>
      request<WebhookEndpoint[]>(`${BASE}/webhooks/endpoints`),
    createEndpoint: (data: WebhookEndpointInput): Promise<WebhookEndpointWithSecret> =>
      request<WebhookEndpointWithSecret>(`${BASE}/webhooks/endpoints`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(data),
      }),
    updateEndpoint: (id: string, data: Partial<WebhookEndpointInput>): Promise<WebhookEndpoint> =>
      request<WebhookEndpoint>(`${BASE}/webhooks/endpoints/${id}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(data),
      }),
    pauseEndpoint: (id: string): Promise<WebhookEndpoint> =>
      request<WebhookEndpoint>(`${BASE}/webhooks/endpoints/${id}/pause`, { method: "POST" }),
    resumeEndpoint: (id: string): Promise<WebhookEndpoint> =>
      request<WebhookEndpoint>(`${BASE}/webhooks/endpoints/${id}/resume`, { method: "POST" }),
    rotateSecret: (id: string): Promise<WebhookEndpointWithSecret> =>
      request<WebhookEndpointWithSecret>(`${BASE}/webhooks/endpoints/${id}/rotate-secret`, {
        method: "POST",
      }),
    deleteEndpoint: (id: string): Promise<void> =>
      request<void>(`${BASE}/webhooks/endpoints/${id}`, { method: "DELETE" }),
    // Doc 17: paginated {items, total, page, page_size, pages} (was a plain array).
    listDeliveries: (filters: WebhookDeliveryFilters = {}): Promise<WebhookDeliveryPage> => {
      const qs = new URLSearchParams();
      for (const [k, v] of Object.entries(filters)) {
        if (v !== undefined && v !== "") qs.set(k, String(v));
      }
      const query = qs.toString();
      return request<WebhookDeliveryPage>(`${BASE}/webhooks/deliveries${query ? `?${query}` : ""}`);
    },
    getDelivery: (id: string): Promise<WebhookDeliveryDetail> =>
      request<WebhookDeliveryDetail>(`${BASE}/webhooks/deliveries/${id}`),
    retryDelivery: (id: string): Promise<WebhookDelivery> =>
      request<WebhookDelivery>(`${BASE}/webhooks/deliveries/${id}/retry`, { method: "POST" }),
    testEndpoint: (id: string): Promise<{ delivery_id: string; status: string }> =>
      request<{ delivery_id: string; status: string }>(`${BASE}/webhooks/endpoints/${id}/test`, {
        method: "POST",
      }),
  },

  widgetKeys: {
    list: (): Promise<WidgetKey[]> => request<WidgetKey[]>(`${BASE}/settings/widget`),
    create: (data: { name: string; allowed_origins?: string[] }): Promise<WidgetKeyWithSecret> =>
      request<WidgetKeyWithSecret>(`${BASE}/settings/widget`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(data),
      }),
    update: (id: string, data: { name?: string; allowed_origins?: string[] }): Promise<WidgetKey> =>
      request<WidgetKey>(`${BASE}/settings/widget/${id}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(data),
      }),
    revoke: (id: string): Promise<void> =>
      request<void>(`${BASE}/settings/widget/${id}`, { method: "DELETE" }),
  },

  invitations: {
    list: (params: InvitationListParams = {}): Promise<Paged<Invitation>> => {
      const q = new URLSearchParams();
      if (params.page) q.set("page", String(params.page));
      if (params.page_size) q.set("page_size", String(params.page_size));
      for (const st of params.status ?? []) q.append("status", st);
      const qs = q.toString();
      return request<Paged<Invitation>>(`${BASE}/invitations${qs ? `?${qs}` : ""}`);
    },
    create: (data: { email: string; role: string }): Promise<Invitation> =>
      request<Invitation>(`${BASE}/invitations`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(data),
      }),
    resend: (id: string): Promise<Invitation> =>
      request<Invitation>(`${BASE}/invitations/${id}/resend`, { method: "POST" }),
    link: (id: string): Promise<InvitationLink> =>
      request<InvitationLink>(`${BASE}/invitations/${id}/link`, { method: "POST" }),
    revoke: (id: string): Promise<void> =>
      request<void>(`${BASE}/invitations/${id}`, { method: "DELETE" }),
    // The token travels in the body, never in the URL (doc 18).
    validate: (token: string): Promise<InviteValidateResponse> =>
      request<InviteValidateResponse>(`${BASE}/invitations/validate`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ token }),
      }),
    accept: (data: {
      token: string;
      name: string;
      password: string;
    }): Promise<InviteAcceptResponse> =>
      request<InviteAcceptResponse>(`${BASE}/invitations/accept`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(data),
      }),
  },

  members: {
    list: (params: MemberListParams = {}): Promise<Paged<TeamMember>> => {
      const q = new URLSearchParams();
      for (const [k, v] of Object.entries(params)) {
        if (v !== undefined && v !== "" && v !== null) q.set(k, String(v));
      }
      const qs = q.toString();
      return request<Paged<TeamMember>>(`${BASE}/members${qs ? `?${qs}` : ""}`);
    },
    changeRole: (id: string, role: string): Promise<MemberChange> =>
      request<MemberChange>(`${BASE}/members/${id}/role`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ role }),
      }),
    deactivate: (id: string): Promise<MemberChange> =>
      request<MemberChange>(`${BASE}/members/${id}/deactivate`, { method: "POST" }),
    reactivate: (id: string, requirePasswordReset = false): Promise<MemberChange> =>
      request<MemberChange>(`${BASE}/members/${id}/reactivate`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ require_password_reset: requirePasswordReset }),
      }),
    remove: (id: string): Promise<MemberChange> =>
      request<MemberChange>(`${BASE}/members/${id}`, { method: "DELETE" }),
  },

  organization: {
    current: (): Promise<CurrentOrganization> =>
      request<CurrentOrganization>(`${BASE}/organizations/current`),
    transferOwnership: (data: {
      new_owner_user_id: string;
      password: string;
    }): Promise<CurrentOrganization> =>
      request<CurrentOrganization>(`${BASE}/organizations/current/transfer-ownership`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(data),
      }),
    requestClosure: (data: {
      confirmation: string;
      reason?: string;
    }): Promise<CurrentOrganization> =>
      request<CurrentOrganization>(`${BASE}/organizations/current/closure-request`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(data),
      }),
    cancelClosure: (): Promise<CurrentOrganization> =>
      request<CurrentOrganization>(`${BASE}/organizations/current/closure-request`, {
        method: "DELETE",
      }),
    // Doc 20: the owner's data export (zip, signed link valid 7 days).
    latestExport: (): Promise<{ export: OrganizationExport | null }> =>
      request(`${BASE}/organizations/current/export`),
    requestExport: (): Promise<OrganizationExport> =>
      request<OrganizationExport>(`${BASE}/organizations/current/export`, { method: "POST" }),
    downloadExport: async (downloadUrl: string): Promise<Blob> => {
      const response = await authFetch(`${BASE}${downloadUrl}`);
      if (!response.ok)
        throw new ApiError(response.status, await response.json().catch(() => null));
      return response.blob();
    },
  },

  usage: {
    summary: (period?: string): Promise<UsageSummaryData> => {
      const q = period ? `?period=${encodeURIComponent(period)}` : "";
      return request(`${BASE}/usage/summary${q}`);
    },
    history: (months = 12): Promise<UsageHistoryRow[]> =>
      request(`${BASE}/usage/history?months=${months}`),
    aiCosts: (months = 6): Promise<AiCostRow[]> =>
      request(`${BASE}/usage/ai-costs?months=${months}`),
    limits: (period?: string): Promise<UsageLimits> => {
      const q = period ? `?period=${encodeURIComponent(period)}` : "";
      return request(`${BASE}/usage/limits${q}`);
    },
    requests: (params?: {
      page?: number;
      page_size?: number;
      status_group?: string;
      api_key_id?: string;
      environment?: string;
    }): Promise<ApiRequestLogPage> => {
      const q = new URLSearchParams();
      if (params?.page) q.set("page", String(params.page));
      if (params?.page_size) q.set("page_size", String(params.page_size));
      if (params?.status_group) q.set("status_group", params.status_group);
      if (params?.api_key_id) q.set("api_key_id", params.api_key_id);
      if (params?.environment) q.set("environment", params.environment);
      const qs = q.toString();
      return request<ApiRequestLogPage>(`${BASE}/usage/requests${qs ? `?${qs}` : ""}`);
    },
    requestsSummary: (days = 30): Promise<ApiRequestSummary> =>
      request<ApiRequestSummary>(`${BASE}/usage/requests/summary?days=${days}`),
  },
};
