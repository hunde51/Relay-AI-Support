import { createFileRoute } from "@tanstack/react-router";
import { useQuery } from "@tanstack/react-query";
import { Building2, Key, TrendingUp, AlertTriangle, Users } from "lucide-react";
import { adminApi } from "@/lib/api/adminClient";
import { KpiCard } from "@/components/dashboard/KpiCard";

export const Route = createFileRoute("/_platform-admin/")({
  head: () => ({ meta: [{ title: "Platform Overview — RelayAI Admin" }] }),
  component: PlatformOverview,
});

function PlatformOverview() {
  const { data, isLoading } = useQuery({
    queryKey: ["platform", "overview"],
    queryFn: adminApi.overview,
    staleTime: 60_000,
  });

  return (
    <div className="px-4 md:px-8 py-6 space-y-6 max-w-5xl mx-auto">
      <header>
        <h1 className="text-xl md:text-2xl font-semibold tracking-tight">Platform overview</h1>
        <p className="text-sm text-muted-foreground mt-1">Summary of all API customer companies and platform activity.</p>
      </header>

      <div className="rounded-md border border-destructive/30 bg-destructive/5 px-4 py-2.5 text-xs text-destructive">
        You are in the RelayAI platform admin portal. Actions here affect all customer companies.
      </div>

      <section className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-4">
        <KpiCard index={0} label="Total companies" value={data?.total_companies ?? "—"} delta="" trend="up" loading={isLoading} icon={<Building2 className="h-4 w-4" />} />
        <KpiCard index={1} label="Active companies" value={data?.active_companies ?? "—"} delta="" trend="up" loading={isLoading} icon={<Users className="h-4 w-4" />} />
        <KpiCard index={2} label="Suspended companies" value={data?.suspended_companies ?? "—"} delta="" trend="down" loading={isLoading} icon={<AlertTriangle className="h-4 w-4" />} />
        <KpiCard index={3} label="Total API keys" value={data?.total_api_keys ?? "—"} delta={data ? `${data.active_api_keys} active` : ""} trend="up" loading={isLoading} icon={<Key className="h-4 w-4" />} />
        <KpiCard index={4} label="API requests (month)" value={data?.total_requests_this_month?.toLocaleString() ?? "—"} delta="" trend="up" loading={isLoading} icon={<TrendingUp className="h-4 w-4" />} />
      </section>
    </div>
  );
}
