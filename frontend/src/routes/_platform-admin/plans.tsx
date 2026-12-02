import { createFileRoute } from "@tanstack/react-router";
import { useQuery } from "@tanstack/react-query";
import { Settings2 } from "lucide-react";
import { Skeleton } from "@/components/ui/skeleton";
import { adminApi } from "@/lib/api/adminClient";

export const Route = createFileRoute("/_platform-admin/plans")({
  head: () => ({ meta: [{ title: "Plans — RelayAI Admin" }] }),
  component: PlansPage,
});

function PlansPage() {
  const { data: plans, isLoading } = useQuery({
    queryKey: ["platform", "plans"],
    queryFn: adminApi.plans,
    staleTime: 300_000,
  });

  return (
    <div className="px-4 md:px-8 py-6 space-y-6 max-w-4xl mx-auto">
      <header>
        <h1 className="text-xl md:text-2xl font-semibold tracking-tight flex items-center gap-2">
          <Settings2 className="h-5 w-5 text-muted-foreground" />
          Plans &amp; entitlements
        </h1>
        <p className="text-sm text-muted-foreground mt-1">
          Platform plan catalog. Assign plans to companies from the company detail page.
        </p>
      </header>

      {isLoading ? (
        <div className="space-y-3">{[1,2,3,4].map(i => <Skeleton key={i} className="h-24 w-full rounded-xl" />)}</div>
      ) : (
        <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
          {(plans ?? []).map((plan) => (
            <div key={plan.id} className="rounded-xl border border-border bg-card p-4 space-y-3">
              <div className="flex items-center justify-between">
                <h2 className="text-sm font-semibold capitalize">{plan.id}</h2>
                <span className="text-xs text-muted-foreground rounded bg-muted px-2 py-0.5 capitalize">{plan.id}</span>
              </div>
              <div className="space-y-1.5 text-xs">
                <div className="flex justify-between text-muted-foreground">
                  <span>Monthly ticket limit</span>
                  <span className="font-medium text-foreground">
                    {plan.entitlements.monthly_ticket_limit?.toLocaleString() ?? "Unlimited"}
                  </span>
                </div>
                <div className="flex justify-between text-muted-foreground">
                  <span>API rate limit (req/min)</span>
                  <span className="font-medium text-foreground">
                    {plan.entitlements.api_rate_limit?.toLocaleString() ?? "Unlimited"}
                  </span>
                </div>
                <div className="flex justify-between text-muted-foreground">
                  <span>Max knowledge docs</span>
                  <span className="font-medium text-foreground">
                    {plan.entitlements.max_knowledge_docs?.toLocaleString() ?? "Unlimited"}
                  </span>
                </div>
              </div>
            </div>
          ))}
        </div>
      )}

      <div className="rounded-xl border border-border bg-card p-4 text-xs text-muted-foreground space-y-1">
        <p className="font-medium text-foreground">Assigning plans</p>
        <p>Open a company's detail page and use the "Change plan" button. Plan changes are recorded in the platform audit trail with a required reason.</p>
        <p>Default entitlement values are applied automatically when a plan is assigned. Custom overrides can be set during assignment.</p>
      </div>
    </div>
  );
}
