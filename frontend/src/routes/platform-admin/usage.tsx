import { useState } from "react";
import { createFileRoute, Link } from "@tanstack/react-router";
import { useQuery } from "@tanstack/react-query";
import { BarChart2, TrendingUp, AlertTriangle, Building2 } from "lucide-react";
import { Skeleton } from "@/components/ui/skeleton";
import { adminApi } from "@/lib/api/adminClient";
import { KpiCard } from "@/components/dashboard/KpiCard";

export const Route = createFileRoute("/platform-admin/usage")({
  head: () => ({ meta: [{ title: "Platform Usage — RelayAI Admin" }] }),
  component: PlatformUsagePage,
});

function PlatformUsagePage() {
  const { data: overview, isLoading } = useQuery({
    queryKey: ["platform", "overview"],
    queryFn: adminApi.overview,
    staleTime: 60_000,
  });

  const { data: companyData } = useQuery({
    queryKey: ["platform", "companies", "top", {}],
    queryFn: () => adminApi.companies({ page: 1, page_size: 10 }),
    staleTime: 60_000,
  });

  return (
    <div className="px-4 md:px-8 py-6 space-y-6 max-w-5xl mx-auto">
      <header>
        <h1 className="text-xl md:text-2xl font-semibold tracking-tight flex items-center gap-2">
          <BarChart2 className="h-5 w-5 text-muted-foreground" />
          Platform usage
        </h1>
        <p className="text-sm text-muted-foreground mt-1">
          Platform-wide API request and company activity summary. Drill into individual companies from the directory.
        </p>
      </header>

      <section className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-4">
        <KpiCard index={0} label="API requests (month)" value={overview?.total_requests_this_month?.toLocaleString() ?? "—"} delta="" trend="up" loading={isLoading} icon={<TrendingUp className="h-4 w-4" />} />
        <KpiCard index={1} label="Active companies" value={overview?.active_companies ?? "—"} delta="" trend="up" loading={isLoading} icon={<Building2 className="h-4 w-4" />} />
        <KpiCard index={2} label="Suspended companies" value={overview?.suspended_companies ?? "—"} delta="" trend="down" loading={isLoading} icon={<AlertTriangle className="h-4 w-4" />} />
      </section>

      <div className="rounded-xl border border-border bg-card p-4 md:p-5 space-y-3">
        <h2 className="text-sm font-semibold">Recent companies</h2>
        <p className="text-xs text-muted-foreground">
          Per-company request breakdowns are available on each company's detail page.
          Navigate to <strong>Companies</strong> and open a company to see its 30-day request summary and top routes.
        </p>
        {companyData ? (
          <div className="rounded-lg border border-border divide-y divide-border">
            {companyData.items.slice(0, 8).map((co) => (
              <div key={co.id} className="flex items-center gap-3 px-4 py-2.5 text-xs">
                <span className="flex-1 font-medium truncate">{co.name}</span>
                <span className="text-muted-foreground capitalize">{co.plan}</span>
                <span className={`rounded px-1.5 py-0.5 text-[10px] ${co.status === "active" ? "bg-green-100 text-green-700" : "bg-red-100 text-red-700"}`}>
                  {co.status}
                </span>
              </div>
            ))}
          </div>
        ) : (
          <Skeleton className="h-32 w-full rounded-lg" />
        )}
      </div>

      <AiCostAlertsCard />

      <StripeEventsCard />

      <div className="rounded-xl border border-border bg-card p-4 text-xs text-muted-foreground space-y-1">
        <p className="font-medium text-foreground">Data source</p>
        <p>API request counts come from the Phase 2 monthly usage aggregate records (UsageRecordORM). Per-request telemetry is available through each company's detail view, sourced from the request log ledger.</p>
      </div>
    </div>
  );
}

function when(value: string | null) {
  return value ? new Date(value.endsWith("Z") ? value : `${value}Z`).toLocaleString() : "—";
}

/** Companies whose AI cost passed AI_COST_ALERT_USD in a month (doc 19). Internal only. */
function AiCostAlertsCard() {
  const { data } = useQuery({
    queryKey: ["platform", "alerts", "ai-cost"],
    queryFn: () => adminApi.aiCostAlerts(),
    staleTime: 60_000,
  });
  return (
    <div className="rounded-xl border border-border bg-card p-4 md:p-5 space-y-3">
      <h2 className="text-sm font-semibold">
        AI cost alerts
        {data && (
          <span className="ml-2 text-xs font-normal text-muted-foreground">
            threshold ${data.threshold_usd.toFixed(2)} per company per month
          </span>
        )}
      </h2>
      {!data ? (
        <Skeleton className="h-16 w-full rounded-lg" />
      ) : data.items.length === 0 ? (
        <p className="text-xs text-muted-foreground">No company has passed the threshold.</p>
      ) : (
        <table className="w-full text-xs">
          <thead className="text-muted-foreground text-left">
            <tr>
              <th className="py-1 font-medium">Company</th>
              <th className="py-1 font-medium">Period</th>
              <th className="py-1 font-medium">Cost at alert</th>
              <th className="py-1 font-medium">Alerted</th>
            </tr>
          </thead>
          <tbody>
            {data.items.map((a) => (
              <tr key={`${a.company_id}-${a.period}`} className="border-t border-border">
                <td className="py-1">
                  <Link
                    to="/platform-admin/companies/$id"
                    params={{ id: a.company_id }}
                    className="hover:underline"
                  >
                    {a.company_name}
                  </Link>
                </td>
                <td className="py-1">{a.period}</td>
                <td className="py-1 font-mono">
                  {a.cost_usd == null ? "—" : `$${a.cost_usd.toFixed(2)}`}
                </td>
                <td className="py-1 text-muted-foreground">{when(a.alerted_at)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}

const EVENT_STATUSES = [
  "all",
  "failed",
  "processed",
  "ignored_manual",
  "stale",
  "ignored_unhandled",
];

/** Verified Stripe webhook events, newest first (doc 19). Failed ones need a look. */
function StripeEventsCard() {
  const [status, setStatus] = useState("all");
  const [page, setPage] = useState(1);
  const { data } = useQuery({
    queryKey: ["platform", "stripe-events", "all", status, page],
    queryFn: () => adminApi.stripeEvents({ page, status: status === "all" ? undefined : status }),
    staleTime: 30_000,
  });
  return (
    <div className="rounded-xl border border-border bg-card p-4 md:p-5 space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="text-sm font-semibold">Stripe events</h2>
        <select
          aria-label="Event status"
          className="h-8 rounded border border-border bg-background px-2 text-xs"
          value={status}
          onChange={(e) => {
            setStatus(e.target.value);
            setPage(1);
          }}
        >
          {EVENT_STATUSES.map((s) => (
            <option key={s} value={s}>
              {s}
            </option>
          ))}
        </select>
      </div>
      {!data ? (
        <Skeleton className="h-16 w-full rounded-lg" />
      ) : data.items.length === 0 ? (
        <p className="text-xs text-muted-foreground">
          No events (manual billing mode records none).
        </p>
      ) : (
        <>
          <table className="w-full text-xs">
            <thead className="text-muted-foreground text-left">
              <tr>
                <th className="py-1 font-medium">Type</th>
                <th className="py-1 font-medium">Status</th>
                <th className="py-1 font-medium">Company</th>
                <th className="py-1 font-medium">Received</th>
              </tr>
            </thead>
            <tbody>
              {data.items.map((e) => (
                <tr key={e.event_id} className="border-t border-border">
                  <td className="py-1 font-mono">{e.type}</td>
                  <td className={`py-1 ${e.status === "failed" ? "text-destructive" : ""}`}>
                    {e.status}
                    {e.error_code ? ` (${e.error_code})` : ""}
                  </td>
                  <td className="py-1">
                    {e.organization_id ? (
                      <Link
                        to="/platform-admin/companies/$id"
                        params={{ id: e.organization_id }}
                        className="hover:underline font-mono"
                      >
                        {e.organization_id}
                      </Link>
                    ) : (
                      "—"
                    )}
                  </td>
                  <td className="py-1 text-muted-foreground">{when(e.received_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {data.pages > 1 && (
            <div className="flex items-center justify-between text-xs text-muted-foreground">
              <span>
                Page {data.page} of {data.pages}
              </span>
              <div className="flex gap-2">
                <button
                  className="rounded border border-border px-2 py-1 disabled:opacity-40"
                  disabled={page <= 1}
                  onClick={() => setPage((p) => p - 1)}
                >
                  Previous
                </button>
                <button
                  className="rounded border border-border px-2 py-1 disabled:opacity-40"
                  disabled={page >= data.pages}
                  onClick={() => setPage((p) => p + 1)}
                >
                  Next
                </button>
              </div>
            </div>
          )}
        </>
      )}
    </div>
  );
}
