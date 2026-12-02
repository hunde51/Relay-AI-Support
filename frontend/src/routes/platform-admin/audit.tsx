import { createFileRoute } from "@tanstack/react-router";
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { ScrollText } from "lucide-react";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import { adminApi } from "@/lib/api/adminClient";

export const Route = createFileRoute("/platform-admin/audit")({
  head: () => ({ meta: [{ title: "Audit Trail — RelayAI Admin" }] }),
  component: AuditPage,
});

const ACTION_LABELS: Record<string, string> = {
  "company.suspend": "Company suspended",
  "company.restore": "Company restored",
  "company.plan_change": "Plan changed",
  "api_key.admin_revoke": "Key revoked (admin)",
};

function AuditPage() {
  const [action, setAction] = useState("all");
  const [page, setPage] = useState(1);

  const { data, isLoading } = useQuery({
    queryKey: ["platform", "audit", { action, page }],
    queryFn: () => adminApi.audit({
      page,
      action: action !== "all" ? action : undefined,
    } as Parameters<typeof adminApi.audit>[0]),
    staleTime: 30_000,
  });

  return (
    <div className="px-4 md:px-8 py-6 space-y-6 max-w-5xl mx-auto">
      <header>
        <h1 className="text-xl md:text-2xl font-semibold tracking-tight flex items-center gap-2">
          <ScrollText className="h-5 w-5 text-muted-foreground" />
          Platform audit trail
        </h1>
        <p className="text-sm text-muted-foreground mt-1">
          All privileged operator actions. Never contains API secrets or customer payload data.
        </p>
      </header>

      <div className="flex flex-wrap gap-2">
        <Select value={action} onValueChange={(v) => { setAction(v); setPage(1); }}>
          <SelectTrigger className="h-8 w-48 text-xs"><SelectValue /></SelectTrigger>
          <SelectContent>
            <SelectItem value="all">All actions</SelectItem>
            {Object.entries(ACTION_LABELS).map(([k, v]) => (
              <SelectItem key={k} value={k}>{v}</SelectItem>
            ))}
          </SelectContent>
        </Select>
      </div>

      {isLoading ? (
        <div className="space-y-2">{[1,2,3,4,5].map(i => <Skeleton key={i} className="h-14 w-full rounded" />)}</div>
      ) : (
        <>
          <div className="rounded-lg border border-border divide-y divide-border">
            {(data?.items ?? []).length === 0 ? (
              <div className="px-4 py-8 text-center text-sm text-muted-foreground">No audit events found.</div>
            ) : (data?.items ?? []).map((e) => (
              <div key={e.id} className="px-4 py-3 space-y-1">
                <div className="flex items-center gap-3 flex-wrap">
                  <code className="text-xs bg-muted rounded px-1.5 py-0.5">{e.action}</code>
                  {e.company_id && (
                    <span className="text-xs text-muted-foreground font-mono">{e.company_id}</span>
                  )}
                  <span className={`ml-auto text-[10px] rounded px-1.5 py-0.5 ${e.outcome === "success" ? "bg-green-100 text-green-700" : "bg-red-100 text-red-700"}`}>
                    {e.outcome}
                  </span>
                  <span className="text-xs text-muted-foreground">
                    {new Date(e.created_at).toLocaleString()}
                  </span>
                </div>
                {e.reason && (
                  <p className="text-xs text-muted-foreground">{e.reason}</p>
                )}
                {(e.before_state || e.after_state) && (
                  <div className="text-[10px] text-muted-foreground font-mono">
                    {e.before_state && <span>before: {JSON.stringify(e.before_state)} </span>}
                    {e.after_state && <span>→ after: {JSON.stringify(e.after_state)}</span>}
                  </div>
                )}
              </div>
            ))}
          </div>

          {data && data.pages > 1 && (
            <div className="flex items-center justify-between text-xs text-muted-foreground">
              <span>Page {page} of {data.pages} · {data.total} events</span>
              <div className="flex gap-2">
                <button disabled={page <= 1} onClick={() => setPage(p => p - 1)}
                  className="rounded border border-border px-2 py-1 hover:bg-accent disabled:opacity-40">Previous</button>
                <button disabled={page >= data.pages} onClick={() => setPage(p => p + 1)}
                  className="rounded border border-border px-2 py-1 hover:bg-accent disabled:opacity-40">Next</button>
              </div>
            </div>
          )}
        </>
      )}
    </div>
  );
}
