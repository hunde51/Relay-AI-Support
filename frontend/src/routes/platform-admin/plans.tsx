import { createFileRoute } from "@tanstack/react-router";
import { useQuery } from "@tanstack/react-query";
import { Settings2 } from "lucide-react";
import { Skeleton } from "@/components/ui/skeleton";
import { adminApi, type PlanLimitKey } from "@/lib/api/adminClient";

const PLAN_ROWS: [PlanLimitKey, string][] = [
  ["max_members", "Seats (members + pending invitations)"],
  ["monthly_ticket_limit", "Monthly ticket limit"],
  ["monthly_api_request_limit", "Monthly API requests"],
  ["api_rate_limit", "API rate limit (req/min)"],
  ["max_knowledge_docs", "Max knowledge docs"],
];

export const Route = createFileRoute("/platform-admin/plans")({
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
                <span className="text-xs text-muted-foreground rounded bg-muted px-2 py-0.5">
                  {plan.legacy ? "legacy — not assignable" : "assignable"}
                </span>
              </div>
              <div className="space-y-1.5 text-xs">
                {PLAN_ROWS.map(([key, label]) => (
                  <div key={key} className="flex justify-between text-muted-foreground">
                    <span>{label}</span>
                    <span className="font-medium text-foreground">
                      {plan.entitlements[key]?.toLocaleString() ?? "Unlimited"}
                    </span>
                  </div>
                ))}
              </div>
            </div>
          ))}
        </div>
      )}

      <div className="rounded-xl border border-border bg-card p-4 text-xs text-muted-foreground space-y-1">
        <p className="font-medium text-foreground">Assigning plans</p>
        <p>Open a company's detail page and use the "Change plan" button. Plan changes are recorded in the platform audit trail with a required reason.</p>
        <p>This is the single plan catalog (doc 18). A company's entitlement is its plan's defaults plus any platform override set on the company page; the company owner can only set lower caps. Legacy plans (growth, business) keep their limits for companies already on them but can't be assigned.</p>
      </div>
    </div>
  );
}
