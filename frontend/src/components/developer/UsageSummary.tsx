import { TrendingUp, Activity, Cpu, Database } from "lucide-react";
import { KpiCard } from "@/components/dashboard/KpiCard";
import { useUsageSummary, useUsageLimits } from "@/lib/queries";

export function UsageSummary() {
  const { data: usage, isLoading } = useUsageSummary();
  const { data: limits } = useUsageLimits();

  // Doc 16: billable /v1 requests this month vs the monthly quota (null = unlimited).
  // The per-minute rate limit is a different limit and is never compared with this total.
  const apiRequestLimit = limits?.limits?.monthly_api_request_limit ?? null;
  const apiRequestsUsed = usage?.api_requests ?? 0;

  function quota() {
    if (!apiRequestLimit) return "no monthly quota";
    const pct = Math.round((apiRequestsUsed / apiRequestLimit) * 100);
    return `${pct}% of ${apiRequestLimit.toLocaleString()}`;
  }

  function aiCost() {
    if (!usage) return "—";
    if (usage.llm_cost_usd == null) return "Admins only";
    return `$${usage.llm_cost_usd.toFixed(4)}`;
  }

  const unpriced = usage?.unpriced_runs ?? 0;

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
        value={aiCost()}
        delta={unpriced > 0 ? `${unpriced} unpriced run${unpriced === 1 ? "" : "s"}` : ""}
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
