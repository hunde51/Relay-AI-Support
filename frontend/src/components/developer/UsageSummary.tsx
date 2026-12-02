import { TrendingUp, Activity, Cpu, Database } from "lucide-react";
import { KpiCard } from "@/components/dashboard/KpiCard";
import { useUsageSummary, useUsageLimits } from "@/lib/queries";

export function UsageSummary() {
  const { data: usage, isLoading } = useUsageSummary();
  const { data: limits } = useUsageLimits();

  const apiRequestLimit = limits?.limits?.api_requests_per_month;
  const apiRequestsUsed = usage?.api_requests ?? 0;

  function quota() {
    if (!apiRequestLimit) return "";
    const pct = Math.round((apiRequestsUsed / apiRequestLimit) * 100);
    return `${pct}% of ${apiRequestLimit.toLocaleString()}`;
  }

  return (
    <section className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4">
      <KpiCard
        index={0}
        label="API requests (month)"
        value={apiRequestsUsed.toLocaleString()}
        delta={quota()}
        trend="up"
        loading={isLoading}
        icon={<TrendingUp className="h-4 w-4" />}
      />
      <KpiCard
        index={1}
        label="AI runs (month)"
        value={(usage?.ai_runs_executed ?? 0).toLocaleString()}
        delta=""
        trend="up"
        loading={isLoading}
        icon={<Activity className="h-4 w-4" />}
      />
      <KpiCard
        index={2}
        label="AI cost (month)"
        value={usage ? `$${usage.llm_cost_usd.toFixed(4)}` : "—"}
        delta=""
        trend="up"
        loading={isLoading}
        icon={<Cpu className="h-4 w-4" />}
      />
      <KpiCard
        index={3}
        label="Knowledge chunks"
        value={(usage?.knowledge_chunks ?? 0).toLocaleString()}
        delta=""
        trend="up"
        loading={isLoading}
        icon={<Database className="h-4 w-4" />}
      />
    </section>
  );
}
