/**
 * Platform admin API client — uses a separate admin JWT (audience: platform-admin).
 * Never shares tokens or identity with the customer developer portal.
 *
 * Doc 20: sensitive actions need a step-up token (``X-Platform-Reauth``, 10 minutes). When the
 * API answers 401 ``reauth_required`` the registered re-auth handler (a dialog in the admin
 * shell) asks for the password and code, and the request is retried once.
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

export function getAdminErrorCode(err: unknown): string | null {
  if (!(err instanceof AdminApiError)) return null;
  const body = err.body as { detail?: unknown } | null;
  const detail = body?.detail as { code?: unknown } | undefined;
  return detail && typeof detail === "object" && typeof detail.code === "string"
    ? detail.code
    : null;
}

export function getAdminErrorMessage(err: unknown, fallback = "Something went wrong."): string {
  if (err instanceof AdminApiError) {
    const body = err.body as Record<string, unknown> | null;
    if (body && typeof body === "object") {
      if (typeof body.detail === "string") return body.detail;
      const detail = body.detail as Record<string, unknown> | undefined;
      if (detail && typeof detail.message === "string") return detail.message;
    }
    return `Request failed (${err.status})`;
  }
  if (err instanceof Error) return err.message;
  return fallback;
}

const TOKEN_KEY = "PLATFORM_ADMIN_TOKEN";
const REAUTH_KEY = "PLATFORM_ADMIN_REAUTH";
const REAUTH_EXP_KEY = "PLATFORM_ADMIN_REAUTH_EXP";

function getAdminToken(): string | null {
  return typeof window !== "undefined" ? localStorage.getItem(TOKEN_KEY) : null;
}

function getReauthToken(): string | null {
  if (typeof window === "undefined") return null;
  const exp = Number(sessionStorage.getItem(REAUTH_EXP_KEY) ?? 0);
  if (!exp || Date.now() > exp - 15_000) return null;
  return sessionStorage.getItem(REAUTH_KEY);
}

export function storeAdminSession(res: { access_token: string; admin_id: string; name: string }) {
  localStorage.setItem(TOKEN_KEY, res.access_token);
  localStorage.setItem("PLATFORM_ADMIN_ID", res.admin_id);
  localStorage.setItem("PLATFORM_ADMIN_NAME", res.name);
}

export function storeReauthToken(token: string, expiresIn: number) {
  sessionStorage.setItem(REAUTH_KEY, token);
  sessionStorage.setItem(REAUTH_EXP_KEY, String(Date.now() + expiresIn * 1000));
}

export function clearAdminSession() {
  localStorage.removeItem(TOKEN_KEY);
  localStorage.removeItem("PLATFORM_ADMIN_ID");
  localStorage.removeItem("PLATFORM_ADMIN_NAME");
  sessionStorage.removeItem(REAUTH_KEY);
  sessionStorage.removeItem(REAUTH_EXP_KEY);
}

type ReauthHandler = () => Promise<boolean>;
let reauthHandler: ReauthHandler | null = null;

/** Registered by the admin shell: shows the re-auth dialog, resolves true once re-authenticated. */
export function setReauthHandler(handler: ReauthHandler | null) {
  reauthHandler = handler;
}

async function adminFetch(path: string, init?: RequestInit, retried = false): Promise<Response> {
  const headers = new Headers(init?.headers as HeadersInit);
  const token = getAdminToken();
  if (token && !headers.has("Authorization")) headers.set("Authorization", `Bearer ${token}`);
  const reauth = getReauthToken();
  if (reauth) headers.set("X-Platform-Reauth", reauth);
  headers.set("Content-Type", "application/json");
  const res = await fetch(`${ADMIN_PREFIX}${path}`, { ...init, headers });
  if (res.ok) return res;
  const body = await res
    .clone()
    .json()
    .catch(() => null);
  const err = new AdminApiError(res.status, body);
  const code = getAdminErrorCode(err);
  if (res.status === 401 && code === "reauth_required" && !retried && reauthHandler) {
    if (await reauthHandler()) return adminFetch(path, init, true);
  }
  if (
    res.status === 401 &&
    (code === "platform_session_invalid" || code === "platform_auth_required") &&
    !path.startsWith("/auth/") &&
    typeof window !== "undefined"
  ) {
    clearAdminSession();
    window.location.href = "/platform-admin/login";
  }
  throw err;
}

async function adminRequest<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await adminFetch(path, init);
  return (await res.json().catch(() => null)) as T;
}

// ── Types ─────────────────────────────────────────────────────────────────────

export type AdminOverview = {
  total_companies: number;
  active_companies: number;
  suspended_companies: number;
  closing_companies?: number;
  closed_companies?: number;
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
  // Doc 20: what the company sees, explicit closure and legal hold.
  suspended_customer_message?: string | null;
  closure_scheduled_for?: string | null;
  closed_at?: string | null;
  legal_hold?: boolean;
  owner_user_id?: string | null;
  billing_source?: "manual" | "stripe";
  subscription_status?: string | null;
  created_at: string;
  updated_at: string;
};

// Doc 19: billing state (no Stripe secrets).
export type AdminBillingState = {
  billing_mode: "manual" | "stripe";
  plan: string;
  billing_source: "manual" | "stripe";
  subscription_status: string | null;
  current_period_end: string | null;
  trial_end: string | null;
  grace_until: string | null;
  stripe_customer_linked: boolean;
};

export type AdminUsageItem = {
  metric: string;
  limit_key: PlanLimitKey;
  used: number | null;
  limit: number | null;
  entitlement: number | null;
  cap: number | null;
  percent: number | null;
  state: string | null;
};

export type StripeEventRow = {
  event_id: string;
  type: string;
  status: string;
  error_code: string | null;
  organization_id: string | null;
  stripe_created_at: string | null;
  received_at: string;
  processed_at: string | null;
};

export type StripeEventPage = {
  items: StripeEventRow[];
  total: number;
  page: number;
  page_size: number;
  pages: number;
};

export type AiCostAlerts = {
  threshold_usd: number;
  items: {
    company_id: string;
    company_name: string;
    period: string;
    cost_usd: number | null;
    threshold_usd: number | null;
    alerted_at: string;
  }[];
};

export type PlanLimitKey =
  | "monthly_ticket_limit"
  | "api_rate_limit"
  | "max_knowledge_docs"
  | "monthly_api_request_limit"
  | "monthly_ai_run_limit"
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
  billing?: AdminBillingState;
  usage_limits?: { period: string; items: AdminUsageItem[]; blocked_emails: number };
  seats: { members: number; pending_invitations: number; used: number; limit: number | null };
  admins: AdminCompanyUser[];
  settings: {
    monthly_ticket_limit: number | null;
    api_rate_limit: number | null;
    max_knowledge_docs: number | null;
  } | null;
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
  actor_admin_id: string | null;
  action: string;
  target_type: string;
  target_id: string;
  company_id: string | null;
  reason: string | null;
  before_state: Record<string, unknown> | null;
  after_state: Record<string, unknown> | null;
  outcome: string;
  request_id?: string | null;
  ip?: string | null;
  user_agent?: string | null;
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

export type PlatformRole = "superadmin" | "operator" | "support" | "readonly";

export type PlatformMe = {
  admin_id: string;
  email: string;
  name: string;
  role: PlatformRole;
  permissions: string[];
  mfa_enabled: boolean;
};

export type AdminSession = {
  access_token: string;
  admin_id: string;
  email: string;
  name: string;
  role: PlatformRole;
  expires_in: number;
};

export type LoginResult =
  | AdminSession
  | { mfa_required: true; mfa_token: string }
  | { mfa_enrollment_required: true; mfa_token: string };

export type MfaEnrollment = { secret: string; otpauth_uri: string; issuer: string };

export type PlatformAdminRow = {
  id: string;
  email: string;
  name: string;
  role: PlatformRole;
  is_active: boolean;
  mfa_enabled: boolean;
  last_login_at: string | null;
  deactivated_at: string | null;
  created_at: string | null;
};

export type PlatformInvitationRow = {
  id: string;
  email: string;
  name: string;
  role: PlatformRole;
  expires_at: string;
  created_at: string;
};

export type PlatformApproval = {
  id: string;
  action: string;
  payload: Record<string, unknown>;
  target_type: string;
  target_id: string;
  company_id: string | null;
  reason: string;
  mode: "approval" | "delay";
  status: string;
  requested_by: string;
  approved_by: string | null;
  decided_by: string | null;
  expires_at: string | null;
  execute_after: string | null;
  decided_at: string | null;
  executed_at: string | null;
  result: Record<string, unknown> | null;
  created_at: string | null;
};

export type ApprovalResponse = { approval: PlatformApproval };

export type AuditFilters = {
  page?: number;
  page_size?: number;
  company_id?: string;
  action?: string;
  outcome?: string;
  target_type?: string;
  target_id?: string;
  from?: string;
  to?: string;
};

/** Permission names (app/core/platform_rbac.py). */
export const PERM = {
  usersRead: "users.read",
  suspend: "companies.suspend",
  planManage: "plan.manage",
  billingManage: "billing.manage",
  keysRevoke: "api_keys.revoke",
  adminsManage: "admins.manage",
  recovery: "recovery",
  closure: "closure.manage",
  legalHold: "legal_hold",
  auditRead: "audit.read",
  auditExport: "audit.export",
  approvals: "approvals",
} as const;

export function can(me: PlatformMe | undefined, permission: string): boolean {
  return Boolean(me?.permissions.includes(permission));
}

function post<T>(path: string, body?: unknown) {
  return adminRequest<T>(path, {
    method: "POST",
    body: body === undefined ? undefined : JSON.stringify(body),
  });
}

// ── API ───────────────────────────────────────────────────────────────────────

export const adminApi = {
  login: (email: string, password: string) => post<LoginResult>("/auth/login", { email, password }),
  mfaVerify: (mfaToken: string, code: string) =>
    post<AdminSession>("/auth/mfa/verify", { mfa_token: mfaToken, code }),
  mfaEnroll: (mfaToken?: string) =>
    post<MfaEnrollment>("/auth/mfa/enroll", { mfa_token: mfaToken ?? null }),
  mfaConfirm: (code: string, mfaToken?: string) =>
    post<{ recovery_codes: string[] } & Partial<AdminSession>>("/auth/mfa/confirm", {
      mfa_token: mfaToken ?? null,
      code,
    }),
  regenerateRecoveryCodes: () => post<{ recovery_codes: string[] }>("/auth/mfa/recovery-codes"),
  reauth: (password: string, code?: string) =>
    post<{ reauth_token: string; expires_in: number }>("/auth/reauth", {
      password,
      code: code || null,
    }),
  logout: () => post<{ logged_out: boolean }>("/auth/logout"),
  changePassword: (currentPassword: string, newPassword: string, code?: string) =>
    post<AdminSession>("/auth/password", {
      current_password: currentPassword,
      new_password: newPassword,
      code: code || null,
    }),
  acceptInvitation: (token: string, password: string, name?: string) =>
    post<{ admin_id: string; email: string; role: PlatformRole }>("/admins/accept", {
      token,
      password,
      name,
    }),

  me: () => adminRequest<PlatformMe>("/auth/me"),

  // Platform admins (superadmin).
  admins: () =>
    adminRequest<{ items: PlatformAdminRow[]; invitations: PlatformInvitationRow[] }>("/admins"),
  inviteAdmin: (email: string, name: string, role: PlatformRole, reason: string) =>
    post<{ invitation?: PlatformInvitationRow; approval?: PlatformApproval }>("/admins/invite", {
      email,
      name,
      role,
      reason,
    }),
  changeAdminRole: (id: string, role: PlatformRole, reason: string) =>
    adminRequest<PlatformAdminRow | ApprovalResponse>(`/admins/${id}/role`, {
      method: "PATCH",
      body: JSON.stringify({ role, reason }),
    }),
  deactivateAdmin: (id: string, reason: string) =>
    post<PlatformAdminRow>(`/admins/${id}/deactivate`, { reason }),
  reactivateAdmin: (id: string, reason: string) =>
    post<PlatformAdminRow>(`/admins/${id}/reactivate`, { reason }),
  resetAdminMfa: (id: string, reason: string) =>
    post<PlatformAdminRow>(`/admins/${id}/mfa/reset`, { reason }),

  // Approvals (two-person rule or 24 h delay).
  approvals: (status?: string) =>
    adminRequest<{ items: PlatformApproval[] }>(`/approvals${status ? `?status=${status}` : ""}`),
  approve: (id: string) => post<PlatformApproval>(`/approvals/${id}/approve`),
  reject: (id: string, reason: string) =>
    post<PlatformApproval>(`/approvals/${id}/reject`, { reason }),
  cancelApproval: (id: string, reason: string) =>
    post<PlatformApproval>(`/approvals/${id}/cancel`, { reason }),

  overview: () => adminRequest<AdminOverview>("/overview"),

  companies: (params?: {
    page?: number;
    page_size?: number;
    search?: string;
    status?: string;
    plan?: string;
  }) => {
    const q = new URLSearchParams();
    if (params?.page) q.set("page", String(params.page));
    if (params?.page_size) q.set("page_size", String(params.page_size));
    if (params?.search) q.set("search", params.search);
    if (params?.status) q.set("status", params.status);
    if (params?.plan) q.set("plan", params.plan);
    return adminRequest<AdminCompanyPage>(`/companies?${q}`);
  },

  company: (id: string) => adminRequest<AdminCompanyDetail>(`/companies/${id}`),

  suspend: (id: string, reason: string, customerMessage: string) =>
    post<AdminCompany>(`/companies/${id}/suspend`, { reason, customer_message: customerMessage }),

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

  // Rescue only (doc 20): reason >= 20 characters + evidence reference. With ``force`` the
  // request goes through an approval (or a 24 h delay).
  setOwner: (id: string, userId: string, reason: string, evidenceRef: string, force = false) =>
    post<AdminCompany | ApprovalResponse>(`/companies/${id}/owner`, {
      user_id: userId,
      reason,
      evidence_ref: evidenceRef,
      force,
    }),
  recoverAdmin: (id: string, userId: string, reason: string, evidenceRef: string) =>
    post<AdminCompanyUser>(`/companies/${id}/users/${userId}/recover-admin`, {
      reason,
      evidence_ref: evidenceRef,
    }),

  // Closure (doc 20): closing for 30 days, then final closure.
  scheduleClosure: (id: string, reason: string, customerMessage?: string) =>
    post<AdminCompany>(`/companies/${id}/closure/schedule`, {
      reason,
      customer_message: customerMessage || null,
    }),
  cancelClosure: (id: string, reason: string) =>
    post<AdminCompany>(`/companies/${id}/closure/cancel`, { reason }),
  finalizeClosureNow: (id: string, reason: string) =>
    post<ApprovalResponse>(`/companies/${id}/closure/finalize-now`, { reason }),
  setLegalHold: (id: string, legalHold: boolean, reason: string) =>
    post<AdminCompany>(`/companies/${id}/legal-hold`, { legal_hold: legalHold, reason }),

  // Doc 19 — billing (platform decisions; each audited with a reason).
  setBillingSource: (id: string, billingSource: "manual" | "stripe", reason: string) =>
    adminRequest<{ billing: AdminBillingState }>(`/companies/${id}/billing/source`, {
      method: "POST",
      body: JSON.stringify({ billing_source: billingSource, reason }),
    }),

  extendGrace: (id: string, graceUntil: string, reason: string) =>
    adminRequest<{ billing: AdminBillingState }>(`/companies/${id}/billing/grace`, {
      method: "POST",
      body: JSON.stringify({ grace_until: graceUntil, reason }),
    }),

  syncBilling: (id: string, reason: string) =>
    adminRequest<{ changed: boolean; billing: AdminBillingState }>(
      `/companies/${id}/billing/sync`,
      {
        method: "POST",
        body: JSON.stringify({ reason }),
      },
    ),

  stripeEvents: (params?: { page?: number; status?: string; company_id?: string }) => {
    const q = new URLSearchParams();
    if (params?.page) q.set("page", String(params.page));
    if (params?.status) q.set("status", params.status);
    if (params?.company_id) q.set("company_id", params.company_id);
    return adminRequest<StripeEventPage>(`/billing/stripe-events?${q}`);
  },

  aiCostAlerts: (period?: string) =>
    adminRequest<AiCostAlerts>(
      `/alerts/ai-cost${period ? `?period=${encodeURIComponent(period)}` : ""}`,
    ),

  companyKeys: (companyId: string) =>
    adminRequest<AdminApiKey[]>(`/companies/${companyId}/api-keys`),

  revokeKey: (companyId: string, keyId: string, reason: string) =>
    adminRequest(`/companies/${companyId}/api-keys/${keyId}/revoke`, {
      method: "POST",
      body: JSON.stringify({ reason }),
    }),

  companyRequests: (companyId: string, days = 30) =>
    adminRequest(`/companies/${companyId}/requests?days=${days}`),

  audit: (params?: AuditFilters) => {
    const q = new URLSearchParams();
    for (const [k, v] of Object.entries(params ?? {})) {
      if (v !== undefined && v !== null && v !== "") q.set(k, String(v));
    }
    return adminRequest<PlatformAuditPage>(`/audit?${q}`);
  },

  // JSON Lines download (superadmin, step-up). Returns the file as a Blob.
  auditExport: async (params: {
    from: string;
    to: string;
    company_id?: string;
    action?: string;
  }) => {
    const q = new URLSearchParams();
    for (const [k, v] of Object.entries(params)) if (v) q.set(k, v);
    const res = await adminFetch(`/audit/export?${q}`);
    return res.blob();
  },
};
