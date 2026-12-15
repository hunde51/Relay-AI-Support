import { createFileRoute, Link } from "@tanstack/react-router";
import { Key, BookOpen, TrendingUp, AlertTriangle, ArrowRight, FileText } from "lucide-react";
import { motion } from "framer-motion";
import { useApiKeys, useKBDocuments, useRequestSummary, useUsageSummary, useUsageLimits } from "@/lib/queries";
import { KpiCard } from "@/dashboards/developer/components/dashboard/KpiCard";
import { OnboardingChecklist } from "@/dashboards/developer/components/dashboard/OnboardingChecklist";
import { IngestionStatusBadge } from "@/dashboards/developer/components/knowledge/IngestionStatusBadge";

export const Route = createFileRoute("/_app/dashboard")({
  head: () => ({
    meta: [
      { title: "Overview — RelayAI" },
      { name: "description", content: "Developer overview for your RelayAI integration." },
    ],
  }),
  component: Dashboard,
});

function Dashboard() {
  const { data: apiKeys = [], isLoading: keysLoading } = useApiKeys();
  const { data: kbDocs = [], isLoading: docsLoading } = useKBDocuments();
  const { data: usage, isLoading: usageLoading } = useUsageSummary();
  // Request logs are admin-only (doc 16).
  const { data: summary } = useRequestSummary(30, usage?.costs_visible === true);
  const { data: limits } = useUsageLimits();

  const activeKeys = apiKeys.filter((k) => k.is_active).length;
  const revokedKeys = apiKeys.filter((k) => k.revoked_at).length;
  const failedDocs = (kbDocs as Array<{ status: string }>).filter((d) => d.status === "failed").length;
  const ingestedDocs = (kbDocs as Array<{ status: string }>).filter((d) => d.status === "ingested").length;
  // Monthly API quota (doc 16); null = unlimited. Not the per-minute rate limit.
  const apiRequestLimit = limits?.limits?.monthly_api_request_limit ?? null;

  return (
    <div className="px-3 md:px-8 py-4 md:py-8 space-y-4 md:space-y-6 max-w-[1400px] mx-auto overflow-x-hidden">
      <header className="flex flex-col gap-1">
        <h1 className="text-xl md:text-2xl font-semibold tracking-tight">Developer overview</h1>
        <p className="text-xs md:text-sm text-muted-foreground">Your integration health, usage, and knowledge status.</p>
      </header>

      {/* Onboarding checklist — hides itself once complete */}
      <OnboardingChecklist />

      {/* KPIs */}
      <section className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4">
        <KpiCard
          index={0}
          label="API requests (month)"
          value={(usage?.api_requests ?? 0).toLocaleString()}
          delta={
            apiRequestLimit
              ? `${Math.round(((usage?.api_requests ?? 0) / apiRequestLimit) * 100)}% of quota`
              : ""
          }
          trend="up"
          loading={usageLoading}
          icon={<TrendingUp className="h-4 w-4" />}
        />
        <KpiCard
          index={1}
          label="Active API keys"
          value={keysLoading ? "—" : activeKeys}
          delta={revokedKeys > 0 ? `${revokedKeys} revoked` : ""}
          trend="up"
          loading={keysLoading}
          icon={<Key className="h-4 w-4" />}
        />
        <KpiCard
          index={2}
          label="Knowledge documents"
          value={docsLoading ? "—" : (kbDocs as unknown[]).length}
          delta={ingestedDocs > 0 ? `${ingestedDocs} indexed` : ""}
          trend="up"
          loading={docsLoading}
          icon={<BookOpen className="h-4 w-4" />}
        />
        <KpiCard
          index={3}
          label="API errors (30d)"
          value={summary ? summary.error_count : "—"}
          delta={summary && summary.total_requests > 0
            ? `${((summary.error_count / summary.total_requests) * 100).toFixed(1)}% error rate`
            : ""}
          trend="down"
          loading={!summary}
          icon={<AlertTriangle className="h-4 w-4" />}
        />
      </section>

      <div className="grid grid-cols-1 xl:grid-cols-2 gap-6">
        {/* API key status */}
        <motion.div
          initial={{ opacity: 0, y: 8 }} animate={{ opacity: 1, y: 0 }}
          transition={{ duration: 0.3, delay: 0.1 }}
          className="rounded-xl border border-border bg-card"
        >
          <div className="flex items-center justify-between px-4 py-3 border-b border-border">
            <div className="flex items-center gap-2">
              <Key className="h-4 w-4 text-muted-foreground" />
              <span className="text-sm font-semibold">API key status</span>
            </div>
            <Link to="/api-keys" className="text-xs text-primary hover:underline flex items-center gap-1">
              Manage <ArrowRight className="h-3 w-3" />
            </Link>
          </div>
          <div className="p-4">
            {keysLoading ? (
              <div className="space-y-2">
                {[1, 2].map((i) => (
                  <div key={i} className="h-10 rounded bg-muted animate-pulse" />
                ))}
              </div>
            ) : apiKeys.length === 0 ? (
              <div className="text-center py-6">
                <p className="text-sm text-muted-foreground">No API keys yet.</p>
                <Link to="/api-keys" className="text-xs text-primary hover:underline mt-1 inline-block">
                  Create your first key →
                </Link>
              </div>
            ) : (
              <div className="space-y-2">
                {apiKeys.slice(0, 4).map((key) => (
                  <div key={key.id} className="flex items-center gap-3 text-sm">
                    <code className="text-xs bg-muted rounded px-1.5 py-0.5">{key.key_prefix}…</code>
                    <span className="truncate flex-1 text-muted-foreground">{key.name}</span>
                    <span className={`text-xs rounded-full px-2 py-0.5 ${
                      key.revoked_at
                        ? "bg-red-100 text-red-700 dark:bg-red-900/30 dark:text-red-400"
                        : key.is_active
                        ? "bg-green-100 text-green-700 dark:bg-green-900/30 dark:text-green-400"
                        : "bg-muted text-muted-foreground"
                    }`}>
                      {key.revoked_at ? "revoked" : key.is_active ? "active" : "inactive"}
                    </span>
                  </div>
                ))}
                {apiKeys.length > 4 && (
                  <Link to="/api-keys" className="text-xs text-muted-foreground hover:text-primary">
                    +{apiKeys.length - 4} more keys
                  </Link>
                )}
              </div>
            )}
          </div>
        </motion.div>

        {/* Knowledge status */}
        <motion.div
          initial={{ opacity: 0, y: 8 }} animate={{ opacity: 1, y: 0 }}
          transition={{ duration: 0.3, delay: 0.15 }}
          className="rounded-xl border border-border bg-card"
        >
          <div className="flex items-center justify-between px-4 py-3 border-b border-border">
            <div className="flex items-center gap-2">
              <BookOpen className="h-4 w-4 text-muted-foreground" />
              <span className="text-sm font-semibold">Knowledge status</span>
            </div>
            <Link to="/knowledge-base" className="text-xs text-primary hover:underline flex items-center gap-1">
              Manage <ArrowRight className="h-3 w-3" />
            </Link>
          </div>
          <div className="p-4">
            {docsLoading ? (
              <div className="space-y-2">
                {[1, 2].map((i) => (
                  <div key={i} className="h-10 rounded bg-muted animate-pulse" />
                ))}
              </div>
            ) : (kbDocs as unknown[]).length === 0 ? (
              <div className="text-center py-6">
                <p className="text-sm text-muted-foreground">No documents uploaded yet.</p>
                <Link to="/knowledge-base" className="text-xs text-primary hover:underline mt-1 inline-block">
                  Upload your first document →
                </Link>
              </div>
            ) : (
              <div className="space-y-2">
                {(kbDocs as Array<{ id: string; title: string; status: string }>).slice(0, 4).map((doc) => (
                  <div key={doc.id} className="flex items-center gap-3 text-sm">
                    <FileText className="h-3.5 w-3.5 text-muted-foreground shrink-0" />
                    <span className="truncate flex-1 text-muted-foreground">{doc.title}</span>
                    <IngestionStatusBadge status={doc.status} />
                  </div>
                ))}
                {failedDocs > 0 && (
                  <Link to="/knowledge-base" className="text-xs text-destructive hover:underline">
                    {failedDocs} document{failedDocs > 1 ? "s" : ""} failed — click to retry
                  </Link>
                )}
                {(kbDocs as unknown[]).length > 4 && (
                  <Link to="/knowledge-base" className="text-xs text-muted-foreground hover:text-primary">
                    +{(kbDocs as unknown[]).length - 4} more documents
                  </Link>
                )}
              </div>
            )}
          </div>
        </motion.div>
      </div>

      {/* Quick links */}
      <motion.section
        initial={{ opacity: 0, y: 8 }} animate={{ opacity: 1, y: 0 }}
        transition={{ duration: 0.3, delay: 0.2 }}
        className="rounded-xl border border-border bg-card p-4 md:p-5"
      >
        <h2 className="text-sm font-semibold mb-3">Quick links</h2>
        <div className="grid grid-cols-1 sm:grid-cols-2 md:grid-cols-3 gap-2">
          {[
            { to: "/api-keys", label: "API Keys", desc: "Create and manage credentials" },
            { to: "/knowledge-base", label: "Knowledge Base", desc: "Upload and index documents" },
            { to: "/usage", label: "Usage & Activity", desc: "Request logs and metrics" },
            { to: "/integrations", label: "Integrations", desc: "Configure webhooks" },
            { to: "/team", label: "Team", desc: "Invite developers" },
            { to: "/settings", label: "Settings", desc: "Company and account settings" },
          ].map((item) => (
            <Link
              key={item.to}
              to={item.to}
              className="group flex items-center justify-between rounded-lg border border-border px-3 py-2.5 hover:bg-accent/50 transition-colors"
            >
              <div>
                <div className="text-sm font-medium">{item.label}</div>
                <div className="text-xs text-muted-foreground">{item.desc}</div>
              </div>
              <ArrowRight className="h-3.5 w-3.5 text-muted-foreground group-hover:text-foreground transition-colors" />
            </Link>
          ))}
        </div>
      </motion.section>
    </div>
  );
}
