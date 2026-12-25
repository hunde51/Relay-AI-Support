import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import {
  api,
  type CustomerListParams,
  type DashboardPeriod,
  type InvitationListParams,
  type MemberListParams,
  type WebhookDeliveryFilters,
  type WebhookEndpointInput,
} from "./api/client";

// ── Query keys ────────────────────────────────────────────────────────────────
export const keys = {
  /** Prefix of every dashboard query: invalidate it after anything that changes tickets. */
  dashboard: ["dashboard"] as const,
  dashboardOverview: (days: number) => ["dashboard", "overview", days] as const,
  notifications: ["notifications"] as const,
  dashboardSummary: ["dashboard", "summary"] as const,
  recentActivity: ["dashboard", "recent-activity"] as const,
  ticketVolume: ["dashboard", "ticket-volume"] as const,
  tickets: (p?: object) => ["tickets", p ?? {}] as const,
  ticket: (id: string) => ["ticket", id] as const,
  ticketMessages: (id: string) => ["ticket", id, "messages"] as const,
  ticketTimeline: (id: string) => ["ticket", id, "timeline"] as const,
  ticketActions: (id: string) => ["ticket", id, "actions"] as const,
  kbDocuments: ["kb", "documents"] as const,
  kbSources: ["kb", "sources"] as const,
  kbChunks: (id: string) => ["kb", "chunks", id] as const,
  kbSearch: (q: string) => ["kb", "search", q] as const,
  kbJobs: (id: string) => ["kb", "jobs", id] as const,
  kbVersions: (id: string) => ["kb", "versions", id] as const,
  analyticsCategories: ["analytics", "categories"] as const,
  analyticsResolution: ["analytics", "resolution"] as const,
  analyticsAutoRate: ["analytics", "auto-rate"] as const,
  analyticsPeakHours: ["analytics", "peak-hours"] as const,
  settingsWorkspace: ["settings", "workspace"] as const,
  settingsAI: ["settings", "ai"] as const,
  settingsNotifications: ["settings", "notifications"] as const,
  settingsIntegrations: ["settings", "integrations"] as const,
  customers: (params?: object) => ["customers", params ?? {}] as const,
  customer: (id: string) => ["customer", id] as const,
  customerTickets: (id: string, page = 1) => ["customer", id, "tickets", page] as const,
  apiKeys: ["api-keys"] as const,
  webhookEndpoints: ["webhooks", "endpoints"] as const,
  webhookDeliveries: ["webhooks", "deliveries"] as const,
  widgetKeys: ["settings", "widget"] as const,
  invitations: ["invitations"] as const,
  members: ["invitations", "members"] as const,
  usageSummary: ["usage", "summary"] as const,
  usageHistory: ["usage", "history"] as const,
  usageAICosts: ["usage", "ai-costs"] as const,
  usageLimits: ["usage", "limits"] as const,
  billing: ["billing"] as const,
};

// ── Dashboard ─────────────────────────────────────────────────────────────────
export const useDashboardOverview = (days: DashboardPeriod) =>
  useQuery({
    queryKey: keys.dashboardOverview(days),
    queryFn: () => api.dashboard.overview(days),
    staleTime: 30_000,
    placeholderData: (previous) => previous, // keep the last numbers while switching period
  });

/** The bell: the organization's notifications addressed to everyone or to this user. */
export const useNotifications = (userId: string | null | undefined) =>
  useQuery({
    queryKey: keys.notifications,
    queryFn: api.notifications.list,
    enabled: !!userId,
    staleTime: 60_000,
    refetchInterval: 120_000,
    select: (rows) => rows.filter((n) => n.user_id === null || n.user_id === userId),
  });

export function useMarkNotificationRead() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: api.notifications.markRead,
    onSuccess: () => qc.invalidateQueries({ queryKey: keys.notifications }),
  });
}

export const useDashboardSummary = () =>
  useQuery({ queryKey: keys.dashboardSummary, queryFn: api.dashboard.summary });

export const useRecentActivity = () =>
  useQuery({
    queryKey: keys.recentActivity,
    queryFn: api.dashboard.recentActivity,
    staleTime: 30_000,
  });

export const useTicketVolume = () =>
  useQuery({ queryKey: keys.ticketVolume, queryFn: api.dashboard.ticketVolume, staleTime: 60_000 });

// ── Tickets ───────────────────────────────────────────────────────────────────
export const useTicketQuery = (id: string) =>
  useQuery({ queryKey: keys.ticket(id), queryFn: () => api.tickets.get(id), staleTime: 15_000 });

export const useTicketMessages = (id: string) =>
  useQuery({ queryKey: keys.ticketMessages(id), queryFn: () => api.tickets.messages(id) });

export const useTicketTimeline = (id: string) =>
  useQuery({ queryKey: keys.ticketTimeline(id), queryFn: () => api.tickets.timeline(id) });

export const useTicketActions = (id: string) =>
  useQuery({ queryKey: keys.ticketActions(id), queryFn: () => api.ai.suggestedActions(id) });

export const useTicketAudits = (id: string) =>
  useQuery({ queryKey: ["ticket", id, "audits"], queryFn: () => api.ai.audits(id) });

export const useResolveTicket = (id: string) => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () => api.tickets.resolve(id),
    onSuccess: (updated) => {
      qc.setQueryData(keys.ticket(id), updated);
      qc.invalidateQueries({ queryKey: keys.ticketTimeline(id) });
      qc.invalidateQueries({ queryKey: keys.dashboard });
    },
  });
};

export const useEscalateTicket = (id: string) => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () => api.tickets.escalate(id),
    onSuccess: (updated) => {
      qc.setQueryData(keys.ticket(id), updated);
      qc.invalidateQueries({ queryKey: keys.ticketTimeline(id) });
    },
  });
};

export const useSendMessage = (id: string) => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (data: string | { body: string; is_internal?: boolean }) =>
      api.tickets.addMessage(id, typeof data === "string" ? { body: data } : data),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: keys.ticketMessages(id) });
      // A reply can move the ticket (e.g. to waiting_on_customer).
      qc.invalidateQueries({ queryKey: keys.ticket(id) });
      qc.invalidateQueries({ queryKey: keys.ticketTimeline(id) });
    },
  });
};

export const useRunAI = (id: string) => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () => api.ai.run(id),
    onSuccess: () => qc.invalidateQueries({ queryKey: keys.ticketActions(id) }),
  });
};

export const useApproveAction = (ticketId: string) => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (actionId: string) => api.ai.approve(actionId),
    onSuccess: () => qc.invalidateQueries({ queryKey: keys.ticketActions(ticketId) }),
  });
};

export const useRejectAction = (ticketId: string) => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (actionId: string) => api.ai.reject(actionId),
    onSuccess: () => qc.invalidateQueries({ queryKey: keys.ticketActions(ticketId) }),
  });
};

export const useExecuteAction = (ticketId: string) => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (actionId: string) => api.ai.executeAction(actionId),
    onSuccess: () => qc.invalidateQueries({ queryKey: keys.ticketActions(ticketId) }),
  });
};

export const useCloseTicket = (id: string) => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () => api.tickets.close(id),
    onSuccess: (updated) => {
      qc.setQueryData(keys.ticket(id), updated);
      qc.invalidateQueries({ queryKey: keys.ticketTimeline(id) });
      qc.invalidateQueries({ queryKey: keys.dashboard });
    },
  });
};

export const useReopenTicket = (id: string) => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () => api.tickets.reopen(id),
    onSuccess: (updated) => {
      qc.setQueryData(keys.ticket(id), updated);
      qc.invalidateQueries({ queryKey: keys.ticketTimeline(id) });
      qc.invalidateQueries({ queryKey: keys.dashboard });
    },
  });
};

export const useTicketAssignees = () =>
  useQuery({
    queryKey: ["tickets", "assignees"],
    queryFn: () => api.tickets.assignees(),
    staleTime: 60_000,
  });

export const useAssignTicket = (id: string) => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (assigneeId: string | null) => api.tickets.assign(id, assigneeId),
    onSuccess: (updated) => {
      qc.setQueryData(keys.ticket(id), updated);
      qc.invalidateQueries({ queryKey: keys.ticketTimeline(id) });
    },
  });
};

// ── Customers ──────────────────────────────────────────────────────────────────
export const useCustomers = (params: CustomerListParams = {}) =>
  useQuery({
    queryKey: keys.customers(params),
    queryFn: () => api.customers.list(params),
    placeholderData: (previous) => previous,
  });

export const useCustomer = (id: string) =>
  useQuery({
    queryKey: keys.customer(id),
    queryFn: () => api.customers.get(id),
    enabled: Boolean(id),
  });

export const useCustomerTickets = (id: string, page = 1) =>
  useQuery({
    queryKey: keys.customerTickets(id, page),
    queryFn: () => api.customers.getTickets(id, page),
    enabled: Boolean(id),
    placeholderData: (previous) => previous,
  });

export const useArchiveCustomer = (id: string) => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (archived: boolean) =>
      archived ? api.customers.archive(id) : api.customers.unarchive(id),
    onSuccess: (updated) => {
      qc.setQueryData(keys.customer(id), updated);
      qc.invalidateQueries({ queryKey: ["customers"] });
    },
  });
};

// ── Knowledge ─────────────────────────────────────────────────────────────────
export const useKBDocuments = () =>
  useQuery({ queryKey: keys.kbDocuments, queryFn: () => api.knowledge.documents() });

export const useKBSources = () =>
  useQuery({ queryKey: keys.kbSources, queryFn: () => api.knowledge.sources(), staleTime: 60_000 });

export const useKBChunks = (documentId: string | null) =>
  useQuery({
    queryKey: documentId ? keys.kbChunks(documentId) : ["kb", "chunks", "none"],
    queryFn: () => api.knowledge.chunks(documentId as string),
    enabled: Boolean(documentId),
    staleTime: 60_000,
  });

export const useKBSearch = (query: string) =>
  useQuery({
    queryKey: keys.kbSearch(query),
    queryFn: () => api.knowledge.search(query),
    enabled: query.trim().length > 0,
    staleTime: 60_000,
  });

export const useIngestDocument = () => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => api.knowledge.ingest(id),
    onSuccess: () => qc.invalidateQueries({ queryKey: keys.kbDocuments }),
  });
};

export const useKBJobs = (documentId: string | null) =>
  useQuery({
    queryKey: documentId ? keys.kbJobs(documentId) : ["kb", "jobs", "none"],
    queryFn: () => api.knowledge.jobs(documentId as string),
    enabled: Boolean(documentId),
  });

export const useKBVersions = (documentId: string | null) =>
  useQuery({
    queryKey: documentId ? keys.kbVersions(documentId) : ["kb", "versions", "none"],
    queryFn: () => api.knowledge.versions(documentId as string),
    enabled: Boolean(documentId),
  });

/** Any document action; refreshes documents, chunks, jobs, versions and search afterwards. */
export const useKBDocumentAction = <TArgs, TResult>(fn: (args: TArgs) => Promise<TResult>) => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: fn,
    onSettled: () => {
      qc.invalidateQueries({ queryKey: ["kb"] });
    },
  });
};

// ── Analytics ─────────────────────────────────────────────────────────────────
export const useAnalyticsCategories = () =>
  useQuery({
    queryKey: keys.analyticsCategories,
    queryFn: api.analytics.categories,
    staleTime: 60_000,
  });

export const useAnalyticsResolution = () =>
  useQuery({
    queryKey: keys.analyticsResolution,
    queryFn: api.analytics.resolutionTrend,
    staleTime: 60_000,
  });

export const useAnalyticsAutoRate = () =>
  useQuery({
    queryKey: keys.analyticsAutoRate,
    queryFn: api.analytics.autoResolutionRate,
    staleTime: 60_000,
  });

export const useAnalyticsPeakHours = () =>
  useQuery({
    queryKey: keys.analyticsPeakHours,
    queryFn: api.analytics.peakHours,
    staleTime: 60_000,
  });

// ── Settings ──────────────────────────────────────────────────────────────────
export const useWorkspaceSettings = () =>
  useQuery({
    queryKey: keys.settingsWorkspace,
    queryFn: api.settings.workspace,
    staleTime: 120_000,
  });

export const useAISettings = () =>
  useQuery({ queryKey: keys.settingsAI, queryFn: api.settings.ai, staleTime: 120_000 });

export const useNotificationSettings = () =>
  useQuery({
    queryKey: keys.settingsNotifications,
    queryFn: api.settings.notifications,
    staleTime: 120_000,
  });

export const usePatchWorkspace = () => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: api.settings.patchWorkspace,
    onSuccess: (data) => qc.setQueryData(keys.settingsWorkspace, data),
  });
};

export const usePatchAISettings = () => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: api.settings.patchAI,
    onSuccess: (data) => qc.setQueryData(keys.settingsAI, data),
  });
};

// ── API Keys ──────────────────────────────────────────────────────────────────
export const useApiKeys = () =>
  useQuery({ queryKey: keys.apiKeys, queryFn: api.apiKeys.list, staleTime: 30_000 });

export const useCreateApiKey = () => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (data: {
      name: string;
      scopes?: string[];
      environment?: string;
      description?: string;
      expires_in_days?: number;
    }) => api.apiKeys.create(data),
    onSuccess: () => qc.invalidateQueries({ queryKey: keys.apiKeys }),
  });
};

export const useRevokeApiKey = () => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => api.apiKeys.revoke(id),
    onSuccess: () => qc.invalidateQueries({ queryKey: keys.apiKeys }),
  });
};

export const useRotateApiKey = () => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => api.apiKeys.rotate(id),
    onSuccess: () => qc.invalidateQueries({ queryKey: keys.apiKeys }),
  });
};

// ── Webhooks ──────────────────────────────────────────────────────────────────
export const useWebhookEndpoints = () =>
  useQuery({
    queryKey: keys.webhookEndpoints,
    queryFn: api.webhooks.listEndpoints,
    staleTime: 30_000,
  });

export const useCreateWebhookEndpoint = () => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (data: WebhookEndpointInput) => api.webhooks.createEndpoint(data),
    onSuccess: () => qc.invalidateQueries({ queryKey: keys.webhookEndpoints }),
  });
};

export const useWebhookEventCatalog = () =>
  useQuery({
    queryKey: ["webhooks", "events"],
    queryFn: api.webhooks.events,
    staleTime: 3_600_000,
  });

/** Pause, resume, rotate secret and edit; every one refreshes endpoints and deliveries. */
export const useWebhookEndpointAction = () => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (
      a:
        | { kind: "pause" | "resume" | "rotate"; id: string }
        | { kind: "update"; id: string; data: Partial<WebhookEndpointInput> },
    ) => {
      if (a.kind === "update") return api.webhooks.updateEndpoint(a.id, a.data);
      if (a.kind === "pause") return api.webhooks.pauseEndpoint(a.id);
      if (a.kind === "resume") return api.webhooks.resumeEndpoint(a.id);
      return api.webhooks.rotateSecret(a.id);
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: keys.webhookEndpoints });
      qc.invalidateQueries({ queryKey: keys.webhookDeliveries });
    },
  });
};

export const useWebhookDelivery = (id: string | null) =>
  useQuery({
    queryKey: [...keys.webhookDeliveries, "detail", id],
    queryFn: () => api.webhooks.getDelivery(id as string),
    enabled: !!id,
  });

export const useRetryWebhookDelivery = () => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => api.webhooks.retryDelivery(id),
    onSuccess: () => qc.invalidateQueries({ queryKey: keys.webhookDeliveries }),
  });
};

export const useDeleteWebhookEndpoint = () => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => api.webhooks.deleteEndpoint(id),
    onSuccess: () => qc.invalidateQueries({ queryKey: keys.webhookEndpoints }),
  });
};

export const useWebhookDeliveries = (filters: WebhookDeliveryFilters = {}) =>
  useQuery({
    queryKey: [...keys.webhookDeliveries, filters],
    queryFn: () => api.webhooks.listDeliveries(filters),
    staleTime: 30_000,
  });

export const useTestWebhookEndpoint = () => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => api.webhooks.testEndpoint(id),
    onSuccess: () => qc.invalidateQueries({ queryKey: keys.webhookDeliveries }),
  });
};

// ── Widget keys ───────────────────────────────────────────────────────────────
export const useWidgetKeys = () =>
  useQuery({ queryKey: keys.widgetKeys, queryFn: api.widgetKeys.list, staleTime: 30_000 });

export const useCreateWidgetKey = () => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (data: { name: string; allowed_origins?: string[] }) => api.widgetKeys.create(data),
    onSuccess: () => qc.invalidateQueries({ queryKey: keys.widgetKeys }),
  });
};

export const useUpdateWidgetKey = () => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({
      id,
      data,
    }: {
      id: string;
      data: { name?: string; allowed_origins?: string[] };
    }) => api.widgetKeys.update(id, data),
    onSuccess: () => qc.invalidateQueries({ queryKey: keys.widgetKeys }),
  });
};

export const useRevokeWidgetKey = () => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => api.widgetKeys.revoke(id),
    onSuccess: () => qc.invalidateQueries({ queryKey: keys.widgetKeys }),
  });
};

// ── Team: members, invitations, organization (doc 18) ─────────────────────────
function invalidateTeam(qc: ReturnType<typeof useQueryClient>) {
  qc.invalidateQueries({ queryKey: keys.invitations });
  qc.invalidateQueries({ queryKey: ["members"] });
  qc.invalidateQueries({ queryKey: ["settings", "plan"] });
  qc.invalidateQueries({ queryKey: ["organization", "current"] });
}

export const useInvitations = (params: InvitationListParams = {}) =>
  useQuery({
    queryKey: [...keys.invitations, params] as const,
    queryFn: () => api.invitations.list(params),
    staleTime: 30_000,
  });

export const useTeamMembers = (params: MemberListParams = {}) =>
  useQuery({
    queryKey: ["members", params] as const,
    queryFn: () => api.members.list(params),
    staleTime: 30_000,
    placeholderData: (prev) => prev,
  });

export const useCurrentOrganization = () =>
  useQuery({
    queryKey: ["organization", "current"] as const,
    queryFn: api.organization.current,
    staleTime: 60_000,
  });

/** The signed-in user (``/auth/me``); keyed by user id so a new sign-in never reads a stale cache. */
export const useCurrentUser = (userId: string | null) =>
  useQuery({
    queryKey: ["auth", "me", userId] as const,
    queryFn: api.auth.me,
    enabled: Boolean(userId),
    staleTime: 60_000,
  });

export const useCreateInvitation = () => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (data: { email: string; role: string }) => api.invitations.create(data),
    onSuccess: () => invalidateTeam(qc),
  });
};

export const useRevokeInvitation = () => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => api.invitations.revoke(id),
    onSettled: () => invalidateTeam(qc),
  });
};

export const useResendInvitation = () => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => api.invitations.resend(id),
    onSettled: () => invalidateTeam(qc),
  });
};

export const useInvitationLink = () => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => api.invitations.link(id),
    onSettled: () => invalidateTeam(qc),
  });
};

export type MemberAction =
  | { kind: "role"; id: string; role: string }
  | { kind: "deactivate"; id: string }
  | { kind: "reactivate"; id: string; requirePasswordReset: boolean }
  | { kind: "remove"; id: string };

export const useMemberAction = () => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (action: MemberAction) => {
      if (action.kind === "role") return api.members.changeRole(action.id, action.role);
      if (action.kind === "deactivate") return api.members.deactivate(action.id);
      if (action.kind === "reactivate")
        return api.members.reactivate(action.id, action.requirePasswordReset);
      return api.members.remove(action.id);
    },
    onSettled: () => invalidateTeam(qc),
  });
};

export const useTransferOwnership = () => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: api.organization.transferOwnership,
    onSuccess: () => invalidateTeam(qc),
  });
};

export const useOrganizationClosure = () => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (data: { confirmation: string; reason?: string } | null) =>
      data ? api.organization.requestClosure(data) : api.organization.cancelClosure(),
    onSettled: () => invalidateTeam(qc),
  });
};

export const useOrganizationExport = (enabled: boolean) =>
  useQuery({
    queryKey: ["organization", "export"] as const,
    queryFn: api.organization.latestExport,
    enabled,
    // Poll while an export is being built.
    refetchInterval: (q) => {
      const status = q.state.data?.export?.status;
      return status === "queued" || status === "running" ? 5_000 : false;
    },
  });

export const useRequestOrganizationExport = () => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: api.organization.requestExport,
    onSettled: () => qc.invalidateQueries({ queryKey: ["organization", "export"] }),
  });
};

export const useValidateInvite = (token: string) =>
  useQuery({
    queryKey: ["invitations", "validate", token] as const,
    queryFn: () => api.invitations.validate(token),
    enabled: Boolean(token),
    retry: false,
    staleTime: 300_000,
  });

export const useAcceptInvitation = () =>
  useMutation({
    mutationFn: (data: { token: string; name: string; password: string }) =>
      api.invitations.accept(data),
  });

// ── Usage ──────────────────────────────────────────────────────────────────
export const useUsageSummary = (period?: string) =>
  useQuery({
    queryKey: [...keys.usageSummary, period ?? ""] as const,
    queryFn: () => api.usage.summary(period),
    staleTime: 60_000,
  });

export const useUsageHistory = (months = 12) =>
  useQuery({
    queryKey: [...keys.usageHistory, months] as const,
    queryFn: () => api.usage.history(months),
    staleTime: 120_000,
  });

export const useUsageAICosts = (months = 6) =>
  useQuery({
    queryKey: [...keys.usageAICosts, months] as const,
    queryFn: () => api.usage.aiCosts(months),
    staleTime: 120_000,
  });

export const useUsageLimits = (period?: string) =>
  useQuery({
    queryKey: [...keys.usageLimits, period ?? ""] as const,
    queryFn: () => api.usage.limits(period),
    staleTime: 60_000,
  });

export const useRequestHistory = (
  params?: {
    page?: number;
    page_size?: number;
    status_group?: string;
    api_key_id?: string;
    environment?: string;
  },
  enabled = true,
) =>
  useQuery({
    queryKey: ["usage", "requests", params ?? {}] as const,
    queryFn: () => api.usage.requests(params),
    staleTime: 30_000,
    // Doc 16: request logs are admin-only (403 for other roles).
    enabled,
  });

export const useRequestSummary = (days = 30, enabled = true) =>
  useQuery({
    queryKey: ["usage", "requests", "summary", days] as const,
    queryFn: () => api.usage.requestsSummary(days),
    staleTime: 60_000,
    enabled,
  });

export const usePatchNotifications = () => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: api.settings.patchNotifications,
    onSuccess: (data) => qc.setQueryData(keys.settingsNotifications, data),
  });
};

// ── Plan & Limits ─────────────────────────────────────────────────────────
export const usePlanSettings = () =>
  useQuery({
    queryKey: ["settings", "plan"] as const,
    queryFn: api.settings.plan,
    staleTime: 60_000,
  });

export const usePatchPlan = () => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: api.settings.patchPlan,
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["settings", "plan"] });
      qc.invalidateQueries({ queryKey: keys.settingsWorkspace });
    },
  });
};

// ── Billing (doc 19) ──────────────────────────────────────────────────────────
export const useBilling = () =>
  useQuery({ queryKey: keys.billing, queryFn: api.billing.get, staleTime: 60_000 });
