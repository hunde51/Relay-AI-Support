import { createFileRoute } from "@tanstack/react-router";
import { useState } from "react";
import { AlertTriangle } from "lucide-react";
import { getApiErrorMessage, type DashboardPeriod } from "@/lib/api/client";
import { useAuth } from "@/lib/auth";
import { useCurrentUser, useDashboardOverview } from "@/lib/queries";
import {
  AttentionStrip,
  GetStarted,
  MetricCards,
  QuickActions,
  RecentActivity,
  TopFeatures,
  UsageOverview,
  Welcome,
  Workflow,
} from "@/dashboards/developer/components/dashboard/Overview";

export const Route = createFileRoute("/_app/dashboard")({
  head: () => ({
    meta: [
      { title: "Overview — RelayAI" },
      { name: "description", content: "Your company's RelayAI setup, API usage and activity." },
    ],
  }),
  component: Dashboard,
});

function Skeleton() {
  const block = "animate-pulse rounded-lg bg-card";
  return (
    <div aria-busy="true" aria-label="Loading overview" className="space-y-4">
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        {[0, 1, 2, 3].map((i) => (
          <div key={i} className={`h-[106px] ${block}`} />
        ))}
      </div>
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
        <div className={`h-48 lg:col-span-2 ${block}`} />
        <div className={`h-48 ${block}`} />
      </div>
      <div className={`h-72 ${block}`} />
    </div>
  );
}

function Dashboard() {
  const [days, setDays] = useState<DashboardPeriod>(30);
  const auth = useAuth();
  const { data: me } = useCurrentUser(auth.userId);
  const { data, error, isLoading, isFetching, refetch } = useDashboardOverview(days);

  return (
    <div className="mx-auto max-w-[1680px] space-y-4 px-3 py-4 md:px-4 md:py-5 xl:px-5">
      <Welcome company={data?.company.name ?? me?.organization_name ?? ""} userName={me?.name} />

      {error && !data ? (
        <div
          role="alert"
          className="flex flex-col items-center gap-3 rounded-lg border border-border bg-card p-8 text-center"
        >
          <AlertTriangle className="h-5 w-5 text-destructive" aria-hidden="true" />
          <p className="text-sm">{getApiErrorMessage(error, "We could not load your overview.")}</p>
          <button
            type="button"
            onClick={() => void refetch()}
            disabled={isFetching}
            className="rounded-md bg-primary px-3 py-1.5 text-sm font-medium text-primary-foreground disabled:opacity-60"
          >
            Try again
          </button>
        </div>
      ) : isLoading || !data ? (
        <Skeleton />
      ) : (
        <div className="space-y-4">
          <AttentionStrip data={data} />
          <MetricCards data={data} />

          <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
            <div className="lg:col-span-2">
              <GetStarted onboarding={data.onboarding} />
            </div>
            <QuickActions />
          </div>

          <div className="grid grid-cols-1 items-start gap-4 lg:grid-cols-3">
            <div
              className={`grid grid-cols-1 gap-4 lg:col-span-2 xl:grid-cols-5 ${isFetching ? "opacity-70 transition-opacity" : ""}`}
            >
              <div className="xl:col-span-3">
                <UsageOverview data={data} days={days} onDaysChange={setDays} />
              </div>
              <div className="xl:col-span-2">
                <TopFeatures data={data} />
              </div>
            </div>
            <RecentActivity items={data.recent_activity} />
          </div>

          <Workflow data={data} days={days} />
        </div>
      )}
    </div>
  );
}
