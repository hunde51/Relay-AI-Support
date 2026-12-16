import { createFileRoute } from "@tanstack/react-router";
import { useState } from "react";
import { Activity, TrendingUp, Clock, AlertTriangle, MailWarning } from "lucide-react";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { useUsageSummary, useUsageHistory, useUsageLimits, useRequestHistory, useRequestSummary } from "@/lib/queries";
import { currentPeriod, isValidPeriod, type UsageLimitItem } from "@/lib/api/client";
import { UsageSummary } from "@/dashboards/developer/components/usage/UsageSummary";
import { RequestActivityTable } from "@/dashboards/developer/components/usage/RequestActivityTable";
import { KpiCard } from "@/dashboards/developer/components/dashboard/KpiCard";
import {
  AreaChart, Area, ResponsiveContainer, XAxis, YAxis, Tooltip, CartesianGrid,
} from "recharts";

export const Route = createFileRoute("/_app/usage")({
  head: () => ({
    meta: [
      { title: "Usage & Activity — RelayAI" },
      { name: "description", content: "API request history, usage trends, and plan limits." },
    ],
  }),
  component: UsagePage,
});

function UsagePage() {
  const [statusGroup, setStatusGroup] = useState<string | undefined>(undefined);
  const [environment, setEnvironment] = useState<string | undefined>(undefined);
  const [page, setPage] = useState(1);
  const [periodInput, setPeriodInput] = useState(currentPeriod());
  const periodValid = isValidPeriod(periodInput);
  const period = periodValid ? periodInput : currentPeriod();

  const { data: periodUsage } = useUsageSummary(period);
  // Request logs are admin-only (doc 16); costs_visible mirrors that permission.
  const isAdmin = periodUsage?.costs_visible === true;
  const { data: requestPage, isLoading: reqLoading } = useRequestHistory(
    {
      page,
      page_size: 25,
      status_group: statusGroup,
      environment,
    },
    isAdmin,
  );
  const { data: summary } = useRequestSummary(30, isAdmin);
  const { data: usageHistory = [] } = useUsageHistory(6);
  const { data: limits } = useUsageLimits(period);

  const historyItems = usageHistory.map((r) => ({
    period: r.period.slice(0, 7),
    requests: r.api_requests,
  }));

  return (
    <div className="px-3 md:px-8 py-4 md:py-8 space-y-6 max-w-5xl mx-auto">
      <header>
        <h1 className="text-xl md:text-2xl font-semibold tracking-tight flex items-center gap-2">
          <Activity className="h-5 w-5 text-muted-foreground" />
          Usage &amp; Activity
        </h1>
        <p className="text-sm text-muted-foreground mt-1">
          API request history, usage metrics, and plan limits. Periods are UTC calendar months.
        </p>
      </header>

      <UsageSummary />

      <section className="rounded-xl border border-border bg-card p-4 md:p-5 space-y-3">
        <div className="flex flex-wrap items-end justify-between gap-3">
          <h2 className="text-sm font-semibold">
            Period {period}
            {periodUsage?.closed && (
              <span className="ml-2 text-xs font-normal text-muted-foreground">(closed)</span>
            )}
          </h2>
          <label className="flex flex-col gap-1 text-xs text-muted-foreground">
            Billing period
            <input
              type="month"
              className="h-8 rounded border border-border bg-background px-2 text-xs text-foreground"
              value={periodInput}
              max={currentPeriod()}
              onChange={(e) => setPeriodInput(e.target.value)}
              aria-invalid={!periodValid}
            />
          </label>
        </div>
        {!periodValid && (
          <p className="text-xs text-destructive">
            Choose a month in the format YYYY-MM that is not in the future.
          </p>
        )}
        {periodUsage && (
          <div className="grid grid-cols-2 gap-x-6 gap-y-1 text-xs sm:grid-cols-4">
            <span className="text-muted-foreground">Tickets</span>
            <span className="font-mono">{periodUsage.tickets_created.toLocaleString()}</span>
            <span className="text-muted-foreground">AI runs</span>
            <span className="font-mono">{periodUsage.ai_runs_executed.toLocaleString()}</span>
            <span className="text-muted-foreground">Billable API requests</span>
            <span className="font-mono">{periodUsage.api_requests.toLocaleString()}</span>
            <span className="text-muted-foreground">LLM tokens</span>
            <span className="font-mono">{periodUsage.llm_total_tokens.toLocaleString()}</span>
            {periodUsage.costs_visible && (
              <>
                <span className="text-muted-foreground">AI cost</span>
                <span className="font-mono">${(periodUsage.llm_cost_usd ?? 0).toFixed(4)}</span>
              </>
            )}
            <span className="text-muted-foreground">Unpriced AI runs</span>
            <span className="font-mono">{periodUsage.unpriced_runs.toLocaleString()}</span>
          </div>
        )}
        {periodUsage && (
          <div className="rounded-lg border border-dashed border-border p-3 text-xs">
            <div className="mb-1 font-medium">
              Test environment <span className="text-muted-foreground">— not billed</span>
            </div>
            <div className="flex flex-wrap gap-x-6 gap-y-1 text-muted-foreground">
              <span>{periodUsage.test_environment.tickets_created.toLocaleString()} tickets</span>
              <span>{periodUsage.test_environment.ai_runs_executed.toLocaleString()} AI runs</span>
              <span>{periodUsage.test_environment.api_requests.toLocaleString()} API requests</span>
            </div>
          </div>
        )}
      </section>

      {summary && (
        <section className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4">
          <KpiCard
            index={0}
            label="Requests (30d)"
            value={summary.total_requests.toLocaleString()}
            delta=""
            trend="up"
            loading={false}
            icon={<TrendingUp className="h-4 w-4" />}
          />
          <KpiCard
            index={1}
            label="Success rate"
            value={summary.total_requests > 0
              ? `${((summary.success_count / summary.total_requests) * 100).toFixed(1)}%`
              : "—"}
            delta=""
            trend="up"
            loading={false}
            icon={<Activity className="h-4 w-4" />}
          />
          <KpiCard
            index={2}
            label="4xx errors"
            value={summary.error_4xx.toLocaleString()}
            delta=""
            trend="down"
            loading={false}
            icon={<AlertTriangle className="h-4 w-4" />}
          />
          <KpiCard
            index={3}
            label="Avg latency"
            value={summary.avg_latency_ms != null ? `${summary.avg_latency_ms}ms` : "—"}
            delta=""
            trend="up"
            loading={false}
            icon={<Clock className="h-4 w-4" />}
          />
        </section>
      )}

      {historyItems.length > 1 && (
        <div className="rounded-xl border border-border bg-card p-4 md:p-5">
          <div className="flex items-center gap-2 mb-3">
            <TrendingUp className="h-4 w-4 text-muted-foreground" />
            <span className="text-sm font-semibold">API requests (last 6 months)</span>
          </div>
          <ResponsiveContainer width="100%" height={140}>
            <AreaChart data={historyItems} margin={{ top: 5, right: 10, left: -20, bottom: 0 }}>
              <defs>
                <linearGradient id="g-api" x1="0" y1="0" x2="0" y2="1">
                  <stop offset="0%" stopColor="var(--chart-1)" stopOpacity={0.35} />
                  <stop offset="100%" stopColor="var(--chart-1)" stopOpacity={0} />
                </linearGradient>
              </defs>
              <CartesianGrid stroke="var(--border)" strokeDasharray="3 3" vertical={false} />
              <XAxis dataKey="period" stroke="var(--muted-foreground)" fontSize={10} tickLine={false} axisLine={false} />
              <YAxis stroke="var(--muted-foreground)" fontSize={10} tickLine={false} axisLine={false} />
              <Tooltip
                contentStyle={{
                  background: "var(--popover)",
                  border: "1px solid var(--border)",
                  borderRadius: 8,
                  fontSize: 12,
                }}
              />
              <Area type="monotone" dataKey="requests" stroke="var(--chart-1)" strokeWidth={2} fill="url(#g-api)" />
            </AreaChart>
          </ResponsiveContainer>
        </div>
      )}

      {limits && (
        <div className="rounded-xl border border-border bg-card p-4 md:p-5 space-y-3">
          <div className="flex flex-wrap items-baseline justify-between gap-2">
            <h2 className="text-sm font-semibold">Plan limits — {limits.plan}</h2>
            <span className="text-[11px] text-muted-foreground">
              Limit = the lower of your plan&apos;s entitlement and your own cap
            </span>
          </div>
          {limits.blocked_emails > 0 && (
            <div
              role="status"
              className="flex items-start gap-2 rounded-lg border border-amber-500/40 bg-amber-500/10 p-3 text-xs"
            >
              <MailWarning className="h-4 w-4 shrink-0 text-amber-600" />
              <span>
                {limits.blocked_emails.toLocaleString()} inbound{" "}
                {limits.blocked_emails === 1 ? "email is" : "emails are"} waiting because the
                monthly ticket limit was reached. Nothing is lost: they become tickets, oldest
                first, as soon as the limit allows (next month, a higher cap or a plan change).
              </span>
            </div>
          )}
          <div className="space-y-3">
            {limits.items.map((item) => (
              <LimitRow key={item.metric} item={item} />
            ))}
          </div>
          {limits.counting_rules.length > 0 && (
            <details className="text-xs">
              <summary className="cursor-pointer select-none font-medium">
                How usage is counted
              </summary>
              <ul className="mt-2 list-disc space-y-1 pl-5 text-muted-foreground">
                {limits.counting_rules.map((r, i) => (
                  <li key={i}>{r.rule}</li>
                ))}
              </ul>
            </details>
          )}
        </div>
      )}

      {isAdmin && (
        <Tabs defaultValue="requests">
          <TabsList>
            <TabsTrigger value="requests">Request history</TabsTrigger>
          </TabsList>
          <TabsContent value="requests" className="space-y-4 mt-4">
            <div className="flex flex-wrap gap-2">
              <Select
                value={statusGroup ?? "all"}
                onValueChange={(v) => { setStatusGroup(v === "all" ? undefined : v); setPage(1); }}
              >
                <SelectTrigger className="h-8 w-32 text-xs">
                  <SelectValue placeholder="Status" />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="all">All statuses</SelectItem>
                  <SelectItem value="2xx">2xx Success</SelectItem>
                  <SelectItem value="4xx">4xx Client errors</SelectItem>
                  <SelectItem value="5xx">5xx Server errors</SelectItem>
                </SelectContent>
              </Select>

              <Select
                value={environment ?? "all"}
                onValueChange={(v) => { setEnvironment(v === "all" ? undefined : v); setPage(1); }}
              >
                <SelectTrigger className="h-8 w-36 text-xs">
                  <SelectValue placeholder="Environment" />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="all">All environments</SelectItem>
                  <SelectItem value="production">Production</SelectItem>
                  <SelectItem value="test">Test</SelectItem>
                </SelectContent>
              </Select>
            </div>

            <RequestActivityTable
              items={requestPage?.items ?? []}
              loading={reqLoading}
              total={requestPage?.total}
            />

            {requestPage && requestPage.pages > 1 && (
              <div className="flex items-center justify-between text-xs text-muted-foreground">
                <span>Page {page} of {requestPage.pages}</span>
                <div className="flex gap-2">
                  <button
                    className="rounded border border-border px-2 py-1 hover:bg-accent disabled:opacity-40"
                    disabled={page <= 1}
                    onClick={() => setPage((p) => p - 1)}
                  >
                    Previous
                  </button>
                  <button
                    className="rounded border border-border px-2 py-1 hover:bg-accent disabled:opacity-40"
                    disabled={page >= requestPage.pages}
                    onClick={() => setPage((p) => p + 1)}
                  >
                    Next
                  </button>
                </div>
              </div>
            )}
          </TabsContent>
        </Tabs>
      )}
    </div>
  );
}

const LIMIT_LABELS: Record<UsageLimitItem["metric"], string> = {
  tickets: "Tickets this month",
  api_requests: "API requests this month (quota)",
  api_rate_limit: "API rate limit",
  knowledge_docs: "Knowledge documents",
  ai_runs: "AI runs this month",
  seats: "Seats (members + pending invitations)",
};

const UNIT_LABELS: Record<UsageLimitItem["unit"], string> = {
  tickets_per_month: "per month",
  requests_per_month: "per month",
  requests_per_minute: "requests per minute",
  documents: "documents",
  runs_per_month: "per month",
  seats: "seats",
};

const fmt = (v: number | null | undefined) => (v == null ? "unlimited" : v.toLocaleString());

/** Entitlement (plan + platform override) and the owner's cap, when they differ from the limit. */
function LimitSource({ item }: { item: UsageLimitItem }) {
  if (item.cap == null) return null;
  return (
    <div className="text-[11px] text-muted-foreground">
      Your cap {fmt(item.cap)} · plan entitlement {fmt(item.entitlement)}
    </div>
  );
}

function StateNote({ item }: { item: UsageLimitItem }) {
  const monthly = item.unit.endsWith("per_month");
  if (item.state === "warning") {
    return (
      <p className="text-[11px] text-amber-600">Over 80% used{monthly ? " this month" : ""}.</p>
    );
  }
  if (item.state === "reached" || item.state === "over") {
    const extra =
      item.metric === "tickets" && item.inbound_soft_limit != null
        ? ` New portal and API tickets are refused; widget and email may continue up to ${item.inbound_soft_limit.toLocaleString()}.`
        : item.state === "over"
          ? " Nothing is removed; only new ones are refused."
          : " New ones are refused.";
    return (
      <p className="text-[11px] text-destructive">
        {item.state === "over" ? "Over the limit." : "Limit reached."}
        {extra}
        {monthly ? " Resets on the 1st (UTC)." : ""}
      </p>
    );
  }
  return null;
}

function LimitRow({ item }: { item: UsageLimitItem }) {
  const label = LIMIT_LABELS[item.metric];
  if (item.metric === "api_rate_limit") {
    return (
      <div className="flex justify-between text-xs text-muted-foreground">
        <span>{label}</span>
        <span>
          {item.limit != null ? `${item.limit.toLocaleString()} ${UNIT_LABELS[item.unit]}` : "none"}
        </span>
      </div>
    );
  }
  const used = item.used ?? 0;
  if (item.limit == null) {
    return (
      <div className="flex justify-between text-xs text-muted-foreground">
        <span>{label}</span>
        <span>{used.toLocaleString()} · unlimited</span>
      </div>
    );
  }
  const pct = item.limit > 0 ? Math.min(100, Math.round((used / item.limit) * 100)) : 100;
  const bar =
    item.state === "reached" || item.state === "over"
      ? "bg-destructive"
      : item.state === "warning"
        ? "bg-amber-500"
        : "bg-primary";
  return (
    <div className="space-y-1">
      <div className="flex justify-between text-xs text-muted-foreground">
        <span>{label}</span>
        <span>
          {used.toLocaleString()} / {item.limit.toLocaleString()} {UNIT_LABELS[item.unit]}
        </span>
      </div>
      <div
        className="h-1.5 w-full rounded-full bg-muted overflow-hidden"
        role="progressbar"
        aria-label={label}
        aria-valuenow={pct}
        aria-valuemin={0}
        aria-valuemax={100}
      >
        <div className={`h-full rounded-full transition-all ${bar}`} style={{ width: `${pct}%` }} />
      </div>
      <LimitSource item={item} />
      <StateNote item={item} />
    </div>
  );
}
