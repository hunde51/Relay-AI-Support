/**
 * Platform admin API client — uses a separate admin JWT (audience: platform-admin).
 * Never shares tokens or identity with the customer developer portal.
 */
const BASE = import.meta.env.VITE_API_BASE_URL ?? "http://localhost:8000";
const ADMIN_PREFIX = `${BASE}/platform-admin/api`;

export class AdminApiError extends Error {
  status: number;
  body: unknown;
  constructor(status: number, body: unknown) {
    super(`Admin API request failed with status ${status}`);
    this.name = "AdminApiError";
    this.status = status;
    this.body = body;
  }
}

export function getAdminErrorMessage(err: unknown, fallback = "Something went wrong."): string {
  if (err instanceof AdminApiError) {
    const body = err.body as Record<string, unknown> | null;
    if (body && typeof body === "object") {
      if (typeof body.detail === "string") return body.detail;
    }
    return `Request failed (${err.status})`;
  }
  if (err instanceof Error) return err.message;
  return fallback;
}

function getAdminToken(): string | null {
  return typeof window !== "undefined" ? localStorage.getItem("PLATFORM_ADMIN_TOKEN") : null;
}

async function adminRequest<T>(path: string, init?: RequestInit): Promise<T> {
  const headers = new Headers(init?.headers as HeadersInit);
  const token = getAdminToken();
  if (token) headers.set("Authorization", `Bearer ${token}`);
  headers.set("Content-Type", "application/json");
  const res = await fetch(`${ADMIN_PREFIX}${path}`, { ...init, headers });
  const body = await res.json().catch(() => null);
  if (!res.ok) throw new AdminApiError(res.status, body);
  return body as T;
}

// ── Types ─────────────────────────────────────────────────────────────────────

export type AdminOverview = {
  total_companies: number;
  active_companies: number;
  suspended_companies: number;
  total_api_keys: number;
  active_api_keys: number;
  total_requests_this_month: number;
};

export type AdminCompany = {
  id: string;
  name: string;
  slug: string;
  plan: string;
  region: string;
  status: string;
  suspended_reason: string | null;
  suspended_at: string | null;
  owner_user_id?: string | null;
  created_at: string;
  updated_at: string;
};

export type PlanLimitKey =
  | "monthly_ticket_limit"
  | "api_rate_limit"
  | "max_knowledge_docs"
  | "monthly_api_request_limit"
  | "max_members";
export type PlanLimitMap = Record<PlanLimitKey, number | null>;

// Doc 18: plan defaults → platform overrides → entitlements; company caps → effective limits.
export type LimitBreakdown = {
  plan: string;
  plan_assignable: boolean;
  plan_defaults: PlanLimitMap;
  overrides: PlanLimitMap;
  entitlements: PlanLimitMap;
  self_limits: Partial<Record<PlanLimitKey, number>>;
  effective: PlanLimitMap;
};

export type AdminCompanyUser = {
  id: string;
  organization_id: string;
  name: string;
  email: string;
  role: string;
  status: string;
  created_at: string;
};

export type AdminCompanyDetail = AdminCompany & {
  limits: LimitBreakdown;
  seats: { members: number; pending_invitations: number; used: number; limit: number | null };
  admins: AdminCompanyUser[];
  settings: { monthly_ticket_limit: number | null; api_rate_limit: number | null; max_knowledge_docs: number | null } | null;
  api_keys: { total: number; active: number };
  knowledge_documents: number;
  usage_this_month: { api_requests: number; ai_runs: number; llm_cost_usd: number };
  request_summary_30d: {
    total_requests: number;
    success_count: number;
    error_count: number;
    error_4xx: number;
    error_5xx: number;
    avg_latency_ms: number | null;
    top_routes: { method: string; path: string; count: number }[];
  };
};

export type AdminCompanyPage = {
  items: AdminCompany[];
  total: number;
  page: number;
  page_size: number;
  pages: number;
};

export type PlatformAuditEntry = {
  id: string;
  actor_admin_id: string;
  action: string;
  target_type: string;
  target_id: string;
  company_id: string | null;
  reason: string | null;
  before_state: Record<string, unknown> | null;
  after_state: Record<string, unknown> | null;
  outcome: string;
  created_at: string;
};

export type PlatformAuditPage = {
  items: PlatformAuditEntry[];
  total: number;
  page: number;
  page_size: number;
  pages: number;
};

export type AdminApiKey = {
  id: string;
  name: string;
  key_prefix: string;
  scopes: string[];
  environment: string;
  is_active: boolean;
  last_used_at: string | null;
  expires_at: string | null;
  revoked_at: string | null;
  created_at: string;
};

export type PlanCatalogItem = {
  id: string;
  assignable: boolean;
  legacy: boolean;
  entitlements: PlanLimitMap;
};

// ── API ───────────────────────────────────────────────────────────────────────

export const adminApi = {
  login: (email: string, password: string) =>
    adminRequest<{ access_token: string; admin_id: string; email: string; name: string }>(
      "/auth/login",
      { method: "POST", body: JSON.stringify({ email, password }) }
    ),

  me: () => adminRequest<{ admin_id: string; email: string; name: string }>("/auth/me"),

  overview: () => adminRequest<AdminOverview>("/overview"),

  companies: (params?: { page?: number; page_size?: number; search?: string; status?: string; plan?: string }) => {
    const q = new URLSearchParams();
    if (params?.page) q.set("page", String(params.page));
    if (params?.page_size) q.set("page_size", String(params.page_size));
    if (params?.search) q.set("search", params.search);
    if (params?.status) q.set("status", params.status);
    if (params?.plan) q.set("plan", params.plan);
    return adminRequest<AdminCompanyPage>(`/companies?${q}`);
  },

  company: (id: string) => adminRequest<AdminCompanyDetail>(`/companies/${id}`),

  suspend: (id: string, reason: string) =>
    adminRequest<AdminCompany>(`/companies/${id}/suspend`, {
      method: "POST",
      body: JSON.stringify({ reason }),
    }),

  restore: (id: string, reason: string) =>
    adminRequest<AdminCompany>(`/companies/${id}/restore`, {
      method: "POST",
      body: JSON.stringify({ reason }),
    }),

  assignPlan: (id: string, plan: string, reason: string) =>
    adminRequest(`/companies/${id}/plan`, {
      method: "POST",
      body: JSON.stringify({ plan, reason }),
    }),

  plans: () => adminRequest<PlanCatalogItem[]>("/plans"),

  // Platform overrides of the plan defaults (null = back to the default). Audited with a reason.
  setLimits: (id: string, limits: Partial<PlanLimitMap>, reason: string) =>
    adminRequest(`/companies/${id}/limits`, {
      method: "POST",
      body: JSON.stringify({ limits, reason }),
    }),

  // Rescue only: make an active admin the company owner. Audited with a reason.
  setOwner: (id: string, userId: string, reason: string) =>
    adminRequest<AdminCompany>(`/companies/${id}/owner`, {
      method: "POST",
      body: JSON.stringify({ user_id: userId, reason }),
    }),

  companyKeys: (companyId: string) =>
    adminRequest<AdminApiKey[]>(`/companies/${companyId}/api-keys`),

  revokeKey: (companyId: string, keyId: string, reason: string) =>
    adminRequest(`/companies/${companyId}/api-keys/${keyId}/revoke`, {
      method: "POST",
      body: JSON.stringify({ reason }),
    }),

  companyRequests: (companyId: string, days = 30) =>
    adminRequest(`/companies/${companyId}/requests?days=${days}`),

  audit: (params?: { page?: number; company_id?: string; action?: string }) => {
    const q = new URLSearchParams();
    if (params?.page) q.set("page", String(params.page));
    if (params?.company_id) q.set("company_id", params.company_id);
    if (params?.action) q.set("action", params.action);
    return adminRequest<PlatformAuditPage>(`/audit?${q}`);
  },
};
