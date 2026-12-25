import { createFileRoute, Link } from "@tanstack/react-router";
import { WebhooksSection } from "@/components/developer/WebhooksSection";
import { OrganizationSection } from "@/components/settings/OrganizationSection";
import { BillingSection } from "@/components/settings/BillingSection";
import { useState } from "react";
import {
  Key,
  Webhook,
  Plus,
  Trash2,
  RefreshCw,
  Copy,
  Globe,
  Users,
  Send,
  Ban,
  Activity,
  DollarSign,
  Cpu,
} from "lucide-react";
import {
  useWorkspaceSettings,
  useAISettings,
  useNotificationSettings,
  usePatchWorkspace,
  usePatchAISettings,
  usePatchNotifications,
  useApiKeys,
  useCreateApiKey,
  useRevokeApiKey,
  useRotateApiKey,
  useWidgetKeys,
  useCreateWidgetKey,
  useUpdateWidgetKey,
  useRevokeWidgetKey,
  useUsageSummary,
  useUsageHistory,
  useUsageLimits,
  usePlanSettings,
} from "@/lib/queries";
import { getApiErrorMessage, getApiFieldErrors } from "@/lib/api/client";
import { ORG_NAME_MAX_LENGTH } from "@/features/auth/constants";
import type {
  WorkspaceSettings,
  AISettings,
  AIProposalType,
  AITriggerChannel,
  NotificationSettings,
  ApiKey,
  WidgetKey,
} from "@/lib/api/client";

export const Route = createFileRoute("/_app/settings")({
  head: () => ({
    meta: [
      { title: "Settings — AI SupportOps Hub" },
      { name: "description", content: "Workspace, AI, and notification settings." },
    ],
  }),
  component: Settings,
});

function Settings() {
  const { data: ws, isLoading: wsLoading } = useWorkspaceSettings();
  const { data: ai, isLoading: aiLoading } = useAISettings();
  const { data: notif, isLoading: notifLoading } = useNotificationSettings();
  const { data: apiKeys = [], isLoading: keysLoading } = useApiKeys();

  const { data: planData, isLoading: planLoading } = usePlanSettings();

  const patchWs = usePatchWorkspace();
  const patchAi = usePatchAISettings();
  const patchNotif = usePatchNotifications();
  const createKey = useCreateApiKey();
  const revokeKey = useRevokeApiKey();
  const rotateKey = useRotateApiKey();

  const { data: widgetKeys = [], isLoading: widgetKeysLoading } = useWidgetKeys();
  const createWidgetKey = useCreateWidgetKey();
  const updateWidgetKey = useUpdateWidgetKey();
  const revokeWidgetKey = useRevokeWidgetKey();

  const [newKeyName, setNewKeyName] = useState("");
  const { data: usageSummary, isLoading: usageSummaryLoading } = useUsageSummary();
  const { data: usageHistory = [] } = useUsageHistory(6);
  const { data: usageLimits } = useUsageLimits();

  const [newWidgetName, setNewWidgetName] = useState("");
  const [newWidgetOrigins, setNewWidgetOrigins] = useState("");
  const [newWidgetKeyResult, setNewWidgetKeyResult] = useState<{
    key: string;
    name: string;
  } | null>(null);
  const [editingWidgetId, setEditingWidgetId] = useState<string | null>(null);
  const [editingWidgetOrigins, setEditingWidgetOrigins] = useState("");

  const sections = [
    { id: "workspace", label: "Workspace" },
    { id: "ai", label: "AI Agents" },
    { id: "notifications", label: "Notifications" },
    { id: "api-keys", label: "API Keys" },
    { id: "usage", label: "Usage" },
    { id: "widget", label: "Widget" },
    { id: "organization", label: "Organization" },
    { id: "billing", label: "Billing" },
    { id: "team", label: "Team" },
    { id: "webhooks", label: "Webhooks" },
  ];

  const [activeSection, setActiveSection] = useState(sections[0].id);

  return (
    <div className="px-3 md:px-8 py-4 md:py-8 space-y-4 md:space-y-6 max-w-[900px] mx-auto overflow-x-hidden">
      <header>
        <h1 className="text-xl md:text-2xl font-semibold tracking-tight">Settings</h1>
        <p className="text-xs md:text-sm text-muted-foreground">
          Workspace, AI, and notification settings.
        </p>
      </header>

      {/* Mobile section nav */}
      <nav className="md:hidden overflow-x-auto pb-1 -mx-3 px-3 sticky top-14 z-20 bg-background/90 backdrop-blur-sm border-b border-border">
        <div className="flex gap-1.5 py-2">
          {sections.map((s) => (
            <button
              key={s.id}
              onClick={() => {
                setActiveSection(s.id);
                document
                  .getElementById(`section-${s.id}`)
                  ?.scrollIntoView({ behavior: "smooth", block: "start" });
              }}
              className={`shrink-0 rounded-full border px-2.5 py-1 text-[10px] font-medium transition-colors ${
                activeSection === s.id
                  ? "border-primary/40 bg-primary/10 text-primary"
                  : "border-border bg-card text-muted-foreground"
              }`}
            >
              {s.label}
            </button>
          ))}
        </div>
      </nav>

      <Section id="section-workspace" title="Workspace">
        {wsLoading || !ws ? (
          <SkeletonRows n={3} />
        ) : (
          <>
            <EditableField
              label="Organization"
              value={ws.name}
              saving={patchWs.isPending}
              maxLength={ORG_NAME_MAX_LENGTH}
              onSave={(v) => patchWs.mutateAsync({ name: v })}
            />
            <div className="flex items-center justify-between px-5 py-3 text-sm gap-4">
              <span className="text-muted-foreground shrink-0">Plan</span>
              <span className="inline-flex items-center gap-1.5 rounded-full border border-primary/30 bg-primary/5 px-3 py-0.5 text-xs font-semibold text-primary capitalize">
                {ws.plan}
              </span>
            </div>
            {/* Where the data lives is decided by RelayAI, not edited here. */}
            <div className="flex items-center justify-between px-5 py-3 text-sm gap-4">
              <span className="text-muted-foreground shrink-0">Region</span>
              <span className="font-mono text-right" title="Set by RelayAI">
                {ws.region}
              </span>
            </div>
          </>
        )}
      </Section>

      <Section id="section-ai" title="AI agents">
        {aiLoading || !ai ? (
          <SkeletonRows n={3} />
        ) : (
          <>
            <Toggle
              label="AI enabled"
              checked={ai.ai_enabled}
              saving={patchAi.isPending}
              onChange={(v) => patchAi.mutate({ ai_enabled: v })}
            />
            {ai.ai_enabled && (
              <>
                {TRIGGER_CHANNELS.map(({ channel, label }) => (
                  <Toggle
                    key={channel}
                    label={label}
                    saving={patchAi.isPending}
                    checked={ai.auto_trigger_channels.includes(channel)}
                    onChange={(v) =>
                      patchAi.mutate({
                        auto_trigger_channels: v
                          ? [...ai.auto_trigger_channels, channel]
                          : ai.auto_trigger_channels.filter((c) => c !== channel),
                      })
                    }
                  />
                ))}
                <p className="px-5 py-3 text-xs text-muted-foreground">
                  Each ticket the AI starts on uses your monthly AI runs. You can always start it
                  yourself on a ticket.
                </p>
              </>
            )}
            <Toggle
              label="Answer automatically (no approval)"
              checked={ai.auto_resolve_enabled}
              saving={patchAi.isPending}
              onChange={(v) => patchAi.mutate({ auto_resolve_enabled: v })}
            />
            {ai.auto_resolve_enabled && (
              <>
                {AUTOMATABLE.map(({ type, label }) => (
                  <Toggle
                    key={type}
                    label={label}
                    saving={patchAi.isPending}
                    checked={ai.auto_allowed_types.includes(type)}
                    onChange={(v) =>
                      patchAi.mutate({
                        auto_allowed_types: v
                          ? [...ai.auto_allowed_types, type]
                          : ai.auto_allowed_types.filter((t) => t !== type),
                      })
                    }
                  />
                ))}
                <p className="px-5 py-3 text-xs text-muted-foreground">
                  {ai.auto_execution_available
                    ? `The AI answers from your knowledge base when it is at least ${Math.round(Number(ai.human_approval_threshold) * 100)}% sure and the request is safe. Otherwise it does not answer: it hands the ticket to your team with a note and a notification.`
                    : "Automatic actions are currently switched off for the whole platform, so every proposal still waits for approval."}
                </p>
              </>
            )}
            <EditableField
              label="Minimum confidence to answer (0.70–1.00)"
              value={ai.human_approval_threshold}
              saving={patchAi.isPending}
              onSave={(v) => patchAi.mutate({ human_approval_threshold: v })}
            />
          </>
        )}
      </Section>

      <Section id="section-notifications" title="Notifications">
        {notifLoading || !notif ? (
          <SkeletonRows n={3} />
        ) : (
          <>
            <Toggle
              label="Email digest"
              checked={notif.email_digest_enabled}
              saving={patchNotif.isPending}
              onChange={(v) => patchNotif.mutate({ email_digest_enabled: v })}
            />
            <Toggle
              label="Slack alerts"
              checked={notif.slack_alerts_enabled}
              saving={patchNotif.isPending}
              onChange={(v) => patchNotif.mutate({ slack_alerts_enabled: v })}
            />
            <Toggle
              label="SMS on incidents"
              checked={notif.sms_incidents_enabled}
              saving={patchNotif.isPending}
              onChange={(v) => patchNotif.mutate({ sms_incidents_enabled: v })}
            />
          </>
        )}
      </Section>

      <Section id="section-api-keys" title="API Keys" icon={<Key className="h-4 w-4" />}>
        {keysLoading ? (
          <SkeletonRows n={2} />
        ) : (
          <>
            <div className="flex items-center gap-2 px-5 py-3 border-b border-border">
              <input
                value={newKeyName}
                onChange={(e) => setNewKeyName(e.target.value)}
                placeholder="New key name…"
                className="flex-1 rounded border border-border bg-background px-3 py-1.5 text-sm outline-none focus:border-primary"
                onKeyDown={(e) => {
                  if (e.key === "Enter" && newKeyName.trim()) {
                    createKey.mutate({ name: newKeyName.trim() });
                    setNewKeyName("");
                  }
                }}
              />
              <button
                onClick={() => {
                  if (newKeyName.trim()) {
                    createKey.mutate({ name: newKeyName.trim() });
                    setNewKeyName("");
                  }
                }}
                disabled={createKey.isPending || !newKeyName.trim()}
                className="inline-flex items-center gap-1 rounded-lg bg-primary px-3 py-1.5 text-xs font-medium text-primary-foreground disabled:opacity-50"
              >
                <Plus className="h-3 w-3" /> Create
              </button>
            </div>
            {apiKeys.length === 0 ? (
              <p className="px-5 py-4 text-xs text-muted-foreground">No API keys yet.</p>
            ) : (
              apiKeys.map((k) => (
                <ApiKeyRow
                  key={k.id}
                  keyData={k}
                  onRevoke={() => revokeKey.mutate(k.id)}
                  onRotate={() => rotateKey.mutate(k.id)}
                />
              ))
            )}
          </>
        )}
      </Section>

      <Section id="section-usage" title="Usage & Limits" icon={<Activity className="h-4 w-4" />}>
        {usageSummaryLoading || !usageSummary ? (
          <SkeletonRows n={4} />
        ) : (
          <>
            <div className="px-5 py-3 text-sm space-y-2">
              <div className="flex items-center justify-between">
                <span className="text-muted-foreground">Period</span>
                <span className="font-mono text-xs">{usageSummary.period}</span>
              </div>
              {(planLoading || planData) && (
                <div className="border-t border-border pt-2 mt-2 space-y-3">
                  <div className="text-xs font-semibold uppercase tracking-wider text-muted-foreground">
                    Plan Limits
                  </div>
                  {["tickets", "knowledge_docs"].map((key) => {
                    const usageVal =
                      planData?.usage_vs_limits?.usage?.[
                        key === "tickets" ? "tickets_created" : "knowledge_docs"
                      ] ?? 0;
                    const remaining = planData?.usage_vs_limits?.remaining?.[key] ?? null;
                    const limit =
                      planData?.usage_vs_limits?.limits?.[
                        key === "tickets" ? "monthly_ticket_limit" : "max_knowledge_docs"
                      ] ?? null;
                    if (limit === null) return null;
                    const pct = Math.min(100, Math.round((usageVal / (limit as number)) * 100));
                    const isNear = pct >= 80;
                    const isAt = pct >= 100;
                    return (
                      <div key={key} className="space-y-1">
                        <div className="flex items-center justify-between text-xs">
                          <span className="capitalize text-muted-foreground">
                            {key.replace(/_/g, " ")}
                          </span>
                          <span
                            className={`font-mono ${isAt ? "text-destructive" : isNear ? "text-amber-500" : ""}`}
                          >
                            {usageVal} / {limit}
                            {remaining !== null && (
                              <span className="text-muted-foreground ml-1">({remaining} left)</span>
                            )}
                          </span>
                        </div>
                        <div className="h-1.5 w-full rounded-full bg-muted overflow-hidden">
                          <div
                            className={`h-full rounded-full transition-all ${isAt ? "bg-destructive" : isNear ? "bg-amber-500" : "bg-primary"}`}
                            style={{ width: `${Math.min(pct, 100)}%` }}
                          />
                        </div>
                      </div>
                    );
                  })}
                </div>
              )}
              <div className="flex items-center justify-between">
                <span className="text-muted-foreground">AI runs executed</span>
                <span className="font-mono">{usageSummary.ai_runs_executed}</span>
              </div>
              <div className="flex items-center justify-between">
                <span className="text-muted-foreground">Billable API requests (month)</span>
                <span className="font-mono">
                  {usageSummary.api_requests}
                  {planData?.usage_vs_limits?.limits?.monthly_api_request_limit != null &&
                    ` / ${planData.usage_vs_limits.limits.monthly_api_request_limit}`}
                </span>
              </div>
              {planData?.usage_vs_limits?.limits?.api_rate_limit != null && (
                <div className="space-y-1">
                  <div className="flex items-center justify-between text-xs">
                    <span className="text-muted-foreground">API rate limit</span>
                    <span className="font-mono text-muted-foreground">
                      {planData.usage_vs_limits.limits.api_rate_limit} req/min
                    </span>
                  </div>
                </div>
              )}
              <div className="flex items-center justify-between">
                <span className="text-muted-foreground">LLM tokens used</span>
                <span className="font-mono">{usageSummary.llm_total_tokens.toLocaleString()}</span>
              </div>
              {usageSummary.llm_cost_usd != null && (
                <div className="flex items-center justify-between">
                  <span className="text-muted-foreground">AI cost (USD)</span>
                  <span className="font-mono">${usageSummary.llm_cost_usd.toFixed(4)}</span>
                </div>
              )}
              {usageSummary.unpriced_runs > 0 && (
                <div className="flex items-center justify-between">
                  <span className="text-muted-foreground">Unpriced AI runs</span>
                  <span className="font-mono">{usageSummary.unpriced_runs}</span>
                </div>
              )}
              <div className="flex items-center justify-between">
                <span className="text-muted-foreground">Test environment (not billed)</span>
                <span className="font-mono text-muted-foreground">
                  {usageSummary.test_environment.tickets_created} tickets ·{" "}
                  {usageSummary.test_environment.api_requests} requests
                </span>
              </div>
              <div className="flex items-center justify-between">
                <span className="text-muted-foreground">Knowledge chunks</span>
                <span className="font-mono">{usageSummary.knowledge_chunks}</span>
              </div>
              <div className="flex items-center justify-between">
                <span className="text-muted-foreground">Active users</span>
                <span className="font-mono">{usageSummary.active_users}</span>
              </div>
            </div>
            {usageHistory.length > 0 && (
              <div className="border-t border-border px-5 py-3 text-sm">
                <div className="text-xs font-semibold uppercase tracking-wider text-muted-foreground mb-2">
                  Monthly history
                </div>
                {usageHistory.map((h) => (
                  <div key={h.period} className="flex items-center justify-between py-1 text-xs">
                    <span className="font-mono text-muted-foreground">{h.period}</span>
                    <span className="text-muted-foreground">
                      {h.tickets_created} tickets
                      {h.llm_cost_usd != null && ` · $${h.llm_cost_usd.toFixed(2)} AI cost`}
                    </span>
                  </div>
                ))}
              </div>
            )}
          </>
        )}
      </Section>

      <Section id="section-widget" title="Support Widget" icon={<Globe className="h-4 w-4" />}>
        {widgetKeysLoading ? (
          <SkeletonRows n={2} />
        ) : (
          <>
            <div className="flex flex-col gap-2 px-5 py-3 border-b border-border">
              <div className="flex items-center gap-2">
                <input
                  value={newWidgetName}
                  onChange={(e) => setNewWidgetName(e.target.value)}
                  placeholder="Widget name…"
                  className="flex-1 rounded border border-border bg-background px-3 py-1.5 text-sm outline-none focus:border-primary"
                />
                <button
                  onClick={() => {
                    if (newWidgetName.trim()) {
                      createWidgetKey.mutate(
                        {
                          name: newWidgetName.trim(),
                          allowed_origins: newWidgetOrigins
                            .split("\n")
                            .map((s) => s.trim())
                            .filter(Boolean),
                        },
                        {
                          onSuccess: (data) => {
                            setNewWidgetKeyResult({
                              key: (data as { key: string }).key,
                              name: data.name,
                            });
                            setNewWidgetName("");
                            setNewWidgetOrigins("");
                          },
                        },
                      );
                    }
                  }}
                  disabled={createWidgetKey.isPending || !newWidgetName.trim()}
                  className="inline-flex items-center gap-1 rounded-lg bg-primary px-3 py-1.5 text-xs font-medium text-primary-foreground disabled:opacity-50 shrink-0"
                >
                  <Plus className="h-3 w-3" /> Create
                </button>
              </div>
              <textarea
                value={newWidgetOrigins}
                onChange={(e) => setNewWidgetOrigins(e.target.value)}
                placeholder="Allowed origins (one per line, leave empty for all origins)"
                className="w-full rounded border border-border bg-background px-3 py-1.5 text-xs outline-none focus:border-primary resize-none"
                rows={2}
              />
            </div>

            {newWidgetKeyResult && (
              <div className="px-5 py-3 bg-primary/5 border-b border-border">
                <p className="text-xs font-semibold text-primary mb-1">
                  Widget key created — copy it now, it won't be shown again!
                </p>
                <div className="flex items-center gap-2">
                  <code className="flex-1 text-xs font-mono bg-background rounded px-2 py-1 break-all">
                    {newWidgetKeyResult.key}
                  </code>
                  <button
                    onClick={() => {
                      navigator.clipboard.writeText(newWidgetKeyResult.key).then(() => {
                        setNewWidgetKeyResult(null);
                      });
                    }}
                    className="rounded p-1 text-muted-foreground hover:text-foreground hover:bg-accent shrink-0"
                  >
                    <Copy className="h-3.5 w-3.5" />
                  </button>
                  <button
                    onClick={() => setNewWidgetKeyResult(null)}
                    className="text-xs text-muted-foreground hover:underline shrink-0"
                  >
                    Dismiss
                  </button>
                </div>
                <div className="mt-2 text-xs text-muted-foreground">
                  <p>Embed code:</p>
                  <code className="block bg-background rounded px-2 py-1 mt-1 font-mono text-xs break-all">
                    {`<script src="${import.meta.env.VITE_API_BASE_URL ?? "http://localhost:8000"}/widget.js" data-key="${newWidgetKeyResult.key}" data-color="#6366f1" data-title="Support"></script>`}
                  </code>
                </div>
              </div>
            )}

            {widgetKeys.length === 0 ? (
              <p className="px-5 py-4 text-xs text-muted-foreground">No widget keys yet.</p>
            ) : (
              widgetKeys.map((k) => (
                <WidgetKeyRow
                  key={k.id}
                  keyData={k}
                  onRevoke={() => revokeWidgetKey.mutate(k.id)}
                  onUpdate={(data) => updateWidgetKey.mutate({ id: k.id, data })}
                  editingWidgetId={editingWidgetId}
                  setEditingWidgetId={setEditingWidgetId}
                  editingWidgetOrigins={editingWidgetOrigins}
                  setEditingWidgetOrigins={setEditingWidgetOrigins}
                />
              ))
            )}
          </>
        )}
      </Section>

      <Section id="section-organization" title="Organization, plan & limits">
        <OrganizationSection />
      </Section>

      <Section id="section-billing" title="Billing" icon={<DollarSign className="h-4 w-4" />}>
        <BillingSection />
      </Section>

      <Section id="section-team" title="Team" icon={<Users className="h-4 w-4" />}>
        <div className="px-5 py-3 text-sm flex items-center justify-between gap-4">
          <span className="text-muted-foreground">
            {planData?.seats
              ? `${planData.seats.members} members, ${planData.seats.pending_invitations} pending invitations (${planData.seats.used} / ${planData.seats.limit ?? "unlimited"} seats).`
              : "Members and invitations."}
          </span>
          <Link to="/team" className="text-xs font-medium text-primary hover:underline shrink-0">
            Manage team →
          </Link>
        </div>
      </Section>

      <Section id="section-webhooks" title="Webhooks" icon={<Webhook className="h-4 w-4" />}>
        <WebhooksSection />
      </Section>
    </div>
  );
}

function Section({
  id,
  title,
  children,
  icon,
}: {
  id?: string;
  title: string;
  children: React.ReactNode;
  icon?: React.ReactNode;
}) {
  return (
    <div id={id} className="rounded-xl border border-border bg-card overflow-hidden scroll-mt-16">
      <div className="border-b border-border px-5 py-3 text-sm font-semibold flex items-center gap-2">
        {icon}
        {title}
      </div>
      <div className="divide-y divide-border">{children}</div>
    </div>
  );
}

function ApiKeyRow({
  keyData,
  onRevoke,
  onRotate,
}: {
  keyData: ApiKey;
  onRevoke: () => void;
  onRotate: () => void;
}) {
  const [copied, setCopied] = useState(false);
  const handleCopy = (key: string) => {
    navigator.clipboard.writeText(key).then(() => {
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    });
  };
  return (
    <div className="px-5 py-3 text-sm flex items-center justify-between gap-4">
      <div className="min-w-0">
        <div className="font-medium">{keyData.name}</div>
        <div className="text-xs text-muted-foreground font-mono">
          {keyData.key_prefix}…{keyData.is_active ? "active" : "revoked"}
        </div>
      </div>
      <div className="flex items-center gap-2 shrink-0">
        <button
          onClick={() => handleCopy(keyData.key_prefix)}
          title="Copy prefix"
          className="rounded p-1 text-muted-foreground hover:text-foreground hover:bg-accent"
        >
          <Copy className="h-3.5 w-3.5" />
        </button>
        <button
          onClick={onRotate}
          title="Rotate key"
          className="rounded p-1 text-muted-foreground hover:text-foreground hover:bg-accent"
        >
          <RefreshCw className="h-3.5 w-3.5" />
        </button>
        <button
          onClick={onRevoke}
          title="Revoke key"
          className="rounded p-1 text-destructive/70 hover:text-destructive hover:bg-destructive/10"
        >
          <Trash2 className="h-3.5 w-3.5" />
        </button>
      </div>
    </div>
  );
}

function WidgetKeyRow({
  keyData,
  onRevoke,
  onUpdate,
  editingWidgetId,
  setEditingWidgetId,
  editingWidgetOrigins,
  setEditingWidgetOrigins,
}: {
  keyData: WidgetKey;
  onRevoke: () => void;
  onUpdate: (data: { name?: string; allowed_origins?: string[] }) => void;
  editingWidgetId: string | null;
  setEditingWidgetId: (v: string | null) => void;
  editingWidgetOrigins: string;
  setEditingWidgetOrigins: (v: string) => void;
}) {
  const [copied, setCopied] = useState(false);
  const isEditing = editingWidgetId === keyData.id;

  return (
    <div className="px-5 py-3 text-sm">
      <div className="flex items-center justify-between gap-4">
        <div className="min-w-0">
          <div className="font-medium">{keyData.name}</div>
          <div className="text-xs text-muted-foreground font-mono">
            {keyData.key_prefix}…{keyData.is_active ? "active" : "revoked"}
            {keyData.last_used_at
              ? ` · last used ${new Date(keyData.last_used_at).toLocaleDateString()}`
              : " · never used"}
          </div>
        </div>
        <div className="flex items-center gap-2 shrink-0">
          <button
            onClick={() => {
              setEditingWidgetId(isEditing ? null : keyData.id);
              setEditingWidgetOrigins((keyData.allowed_origins ?? []).join("\n"));
            }}
            title="Edit origins"
            className="rounded p-1 text-muted-foreground hover:text-foreground hover:bg-accent"
          >
            <Globe className="h-3.5 w-3.5" />
          </button>
          <button
            onClick={onRevoke}
            title="Revoke key"
            className="rounded p-1 text-destructive/70 hover:text-destructive hover:bg-destructive/10"
          >
            <Trash2 className="h-3.5 w-3.5" />
          </button>
        </div>
      </div>
      {isEditing && (
        <div className="mt-2 flex flex-col gap-2">
          <textarea
            value={editingWidgetOrigins}
            onChange={(e) => setEditingWidgetOrigins(e.target.value)}
            placeholder="Allowed origins (one per line)"
            className="w-full rounded border border-border bg-background px-2 py-1 text-xs outline-none focus:border-primary resize-none"
            rows={2}
          />
          <div className="flex items-center gap-2">
            <button
              onClick={() => {
                onUpdate({
                  allowed_origins: editingWidgetOrigins
                    .split("\n")
                    .map((s) => s.trim())
                    .filter(Boolean),
                });
                setEditingWidgetId(null);
              }}
              className="text-xs text-primary hover:underline"
            >
              Save
            </button>
            <button
              onClick={() => setEditingWidgetId(null)}
              className="text-xs text-muted-foreground hover:underline"
            >
              Cancel
            </button>
          </div>
        </div>
      )}
    </div>
  );
}

function EditableField({
  label,
  value,
  onSave,
  saving,
  maxLength,
}: {
  label: string;
  value: string;
  onSave: (v: string) => void | Promise<unknown>;
  saving?: boolean;
  maxLength?: number;
}) {
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(value);
  const [error, setError] = useState<string | null>(null);
  // A rejected save keeps the field open with the server's reason.
  const commit = async () => {
    setError(null);
    try {
      await onSave(draft);
      setEditing(false);
    } catch (err) {
      const fields = getApiFieldErrors(err);
      setError(
        Object.values(fields)[0] ?? getApiErrorMessage(err, "Could not save. Please try again."),
      );
    }
  };
  const cancel = () => {
    setEditing(false);
    setError(null);
  };

  return (
    <div className="flex items-center justify-between px-5 py-3 text-sm gap-4">
      <div className="text-muted-foreground shrink-0">{label}</div>
      {editing ? (
        <div className="flex flex-col items-end gap-1">
          <div className="flex items-center gap-2">
            <input
              value={draft}
              onChange={(e) => {
                setDraft(e.target.value);
                setError(null);
              }}
              onKeyDown={(e) => {
                if (e.key === "Enter") void commit();
                if (e.key === "Escape") cancel();
              }}
              maxLength={maxLength}
              aria-label={label}
              aria-invalid={Boolean(error)}
              className="rounded border border-border bg-background px-2 py-1 text-sm outline-none focus:border-primary w-40"
              autoFocus
            />
            <button
              onClick={() => void commit()}
              disabled={saving}
              className="text-xs text-primary hover:underline disabled:opacity-60"
            >
              Save
            </button>
            <button onClick={cancel} className="text-xs text-muted-foreground hover:underline">
              Cancel
            </button>
          </div>
          {error && (
            <p role="alert" className="text-xs text-destructive">
              {error}
            </p>
          )}
        </div>
      ) : (
        <button
          onClick={() => {
            setDraft(value);
            setEditing(true);
          }}
          className="font-mono text-right hover:text-primary transition-colors truncate max-w-[200px]"
          title="Click to edit"
        >
          {saving ? <span className="text-muted-foreground">saving…</span> : value}
        </button>
      )}
    </div>
  );
}

const TRIGGER_CHANNELS: { channel: AITriggerChannel; label: string }[] = [
  { channel: "widget", label: "Start AI on chat widget tickets" },
  { channel: "email", label: "Start AI on email tickets" },
  { channel: "api", label: "Start AI on API tickets" },
];

// What the AI may do on its own. Handing a ticket to the team never needs a switch.
const AUTOMATABLE: { type: AIProposalType; label: string }[] = [
  { type: "customer_reply", label: "Answer customers from the knowledge base" },
  { type: "clarifying_question", label: "Ask customers for missing details" },
  { type: "internal_note", label: "Add internal notes" },
  { type: "escalation", label: "Escalate to a person" },
];

function Toggle({
  label,
  checked,
  onChange,
  saving,
}: {
  label: string;
  checked: boolean;
  onChange: (v: boolean) => void;
  saving?: boolean;
}) {
  return (
    <label className="flex items-center justify-between px-5 py-3 text-sm cursor-pointer">
      <span>{label}</span>
      <span className="relative inline-block">
        <input
          type="checkbox"
          checked={checked}
          onChange={(e) => onChange(e.target.checked)}
          disabled={saving}
          className="peer sr-only"
        />
        <span className="block h-5 w-9 rounded-full bg-muted transition-colors peer-checked:bg-primary peer-disabled:opacity-50" />
        <span className="absolute left-0.5 top-0.5 h-4 w-4 rounded-full bg-background transition-transform peer-checked:translate-x-4" />
      </span>
    </label>
  );
}

function SkeletonRows({ n }: { n: number }) {
  return (
    <>
      {Array.from({ length: n }).map((_, i) => (
        <div key={i} className="flex items-center justify-between px-5 py-3 gap-4">
          <div className="h-4 w-24 rounded shimmer" />
          <div className="h-4 w-32 rounded shimmer" />
        </div>
      ))}
    </>
  );
}
