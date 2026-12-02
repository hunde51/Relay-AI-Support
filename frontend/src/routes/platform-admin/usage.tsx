import { createFileRoute } from "@tanstack/react-router";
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

      <div className="rounded-xl border border-border bg-card p-4 text-xs text-muted-foreground space-y-1">
        <p className="font-medium text-foreground">Data source</p>
        <p>API request counts come from the Phase 2 monthly usage aggregate records (UsageRecordORM). Per-request telemetry is available through each company's detail view, sourced from the request log ledger.</p>
      </div>
    </div>
  );
}
