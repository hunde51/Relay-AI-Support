import { createFileRoute } from "@tanstack/react-router";
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { ScrollText } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import { PERM, adminApi, can, getAdminErrorMessage } from "@/lib/api/adminClient";
import { usePlatformMe } from "@/dashboards/admin/hooks/usePlatformMe";

export const Route = createFileRoute("/platform-admin/audit")({
  head: () => ({ meta: [{ title: "Audit Trail — RelayAI Admin" }] }),
  component: AuditPage,
});

const ACTION_LABELS: Record<string, string> = {
  "company.suspend": "Company suspended",
  "company.restore": "Company restored",
  "company.plan_change": "Plan changed",
  "api_key.admin_revoke": "Key revoked (admin)",
  "company.closure_scheduled": "Closure scheduled",
  "company.closure_canceled": "Closure canceled",
  "company.closure_finalized": "Company closed (final)",
  "company.legal_hold_set": "Legal hold changed",
  "company.owner_reassigned": "Owner reassigned",
  "company.recover_admin": "Admin recovered",
  "admin.invited": "Admin invited",
  "admin.role_changed": "Admin role changed",
  "admin.deactivated": "Admin deactivated",
  "login.success": "Admin sign-in",
  "login.failed": "Failed sign-in",
  "login.locked": "Sign-in locked",
  "mfa.reset": "MFA reset",
  "approval.requested": "Approval requested",
  "approval.approved": "Approval approved",
  "audit.exported": "Audit exported",
  "permission.denied": "Permission denied",
};

function isoDay(d: string, end = false): string | undefined {
  if (!d) return undefined;
  return new Date(`${d}T${end ? "23:59:59" : "00:00:00"}Z`).toISOString();
}

function today(offsetDays = 0): string {
  return new Date(Date.now() + offsetDays * 86_400_000).toISOString().slice(0, 10);
}

function AuditPage() {
  const { data: me } = usePlatformMe();
  const [action, setAction] = useState("all");
  const [outcome, setOutcome] = useState("all");
  const [companyId, setCompanyId] = useState("");
  const [target, setTarget] = useState("");
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [page, setPage] = useState(1);
  const [exporting, setExporting] = useState(false);

  const filters = {
    action: action !== "all" ? action : undefined,
    outcome: outcome !== "all" ? outcome : undefined,
    company_id: companyId.trim() || undefined,
    target_id: target.trim() || undefined,
    from: isoDay(from),
    to: isoDay(to, true),
  };

  const { data, isLoading } = useQuery({
    queryKey: ["platform", "audit", { ...filters, page }],
    queryFn: () => adminApi.audit({ ...filters, page }),
    staleTime: 30_000,
  });

  // Doc 20: superadmin only, re-authentication, at most 366 days, JSON Lines.
  async function exportAudit() {
    setExporting(true);
    try {
      const start = from || today(-30);
      const end = to || today();
      const blob = await adminApi.auditExport({
        from: isoDay(start)!,
        to: isoDay(end, true)!,
        company_id: filters.company_id,
        action: filters.action,
      });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `platform-audit-${start}-${end}.jsonl`;
      a.click();
      URL.revokeObjectURL(url);
    } catch (err) {
      toast.error(getAdminErrorMessage(err));
    } finally {
      setExporting(false);
    }
  }

  function reset<T>(setter: (v: T) => void) {
    return (v: T) => {
      setter(v);
      setPage(1);
    };
  }

  return (
    <div className="px-4 md:px-8 py-6 space-y-6 max-w-5xl mx-auto">
      <header>
        <h1 className="text-xl md:text-2xl font-semibold tracking-tight flex items-center gap-2">
          <ScrollText className="h-5 w-5 text-muted-foreground" />
          Platform audit trail
        </h1>
        <p className="text-sm text-muted-foreground mt-1">
          Every privileged operator action, sensitive read and refusal (append-only, kept 24
          months). Never contains API secrets or customer payload data.
        </p>
      </header>

      <div className="flex flex-wrap gap-2">
        <Select value={action} onValueChange={reset(setAction)}>
          <SelectTrigger className="h-8 w-48 text-xs">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="all">All actions</SelectItem>
            {Object.entries(ACTION_LABELS).map(([k, v]) => (
              <SelectItem key={k} value={k}>
                {v}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        <Select value={outcome} onValueChange={reset(setOutcome)}>
          <SelectTrigger className="h-8 w-32 text-xs">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="all">All outcomes</SelectItem>
            <SelectItem value="success">Success</SelectItem>
            <SelectItem value="refused">Refused</SelectItem>
            <SelectItem value="failed">Failed</SelectItem>
          </SelectContent>
        </Select>
        <Input
          className="h-8 w-40 text-xs"
          placeholder="Company id"
          value={companyId}
          onChange={(e) => reset(setCompanyId)(e.target.value)}
        />
        <Input
          className="h-8 w-40 text-xs"
          placeholder="Target id"
          value={target}
          onChange={(e) => reset(setTarget)(e.target.value)}
        />
        <Input
          className="h-8 w-36 text-xs"
          type="date"
          aria-label="From"
          value={from}
          onChange={(e) => reset(setFrom)(e.target.value)}
        />
        <Input
          className="h-8 w-36 text-xs"
          type="date"
          aria-label="To"
          value={to}
          onChange={(e) => reset(setTo)(e.target.value)}
        />
        {can(me, PERM.auditExport) && (
          <Button
            size="sm"
            variant="outline"
            className="h-8"
            onClick={exportAudit}
            disabled={exporting}
          >
            {exporting ? "Exporting…" : "Export JSONL"}
          </Button>
        )}
      </div>

      {isLoading ? (
        <div className="space-y-2">
          {[1, 2, 3, 4, 5].map((i) => (
            <Skeleton key={i} className="h-14 w-full rounded" />
          ))}
        </div>
      ) : (
        <>
          <div className="rounded-lg border border-border divide-y divide-border">
            {(data?.items ?? []).length === 0 ? (
              <div className="px-4 py-8 text-center text-sm text-muted-foreground">
                No audit events found.
              </div>
            ) : (
              (data?.items ?? []).map((e) => (
                <div key={e.id} className="px-4 py-3 space-y-1">
                  <div className="flex items-center gap-3 flex-wrap">
                    <code className="text-xs bg-muted rounded px-1.5 py-0.5">{e.action}</code>
                    {e.company_id && (
                      <span className="text-xs text-muted-foreground font-mono">
                        {e.company_id}
                      </span>
                    )}
                    {e.target_id && e.target_id !== e.company_id && (
                      <span className="text-xs text-muted-foreground font-mono">
                        {e.target_type} {e.target_id}
                      </span>
                    )}
                    <span
                      className={`ml-auto text-[10px] rounded px-1.5 py-0.5 ${e.outcome === "success" ? "bg-green-100 text-green-700" : "bg-red-100 text-red-700"}`}
                    >
                      {e.outcome}
                    </span>
                    <span className="text-xs text-muted-foreground">
                      {new Date(e.created_at).toLocaleString()}
                    </span>
                  </div>
                  {e.reason && <p className="text-xs text-muted-foreground">{e.reason}</p>}
                  <p className="text-[10px] text-muted-foreground">
                    {e.actor_admin_id ?? "anonymous"}
                    {e.ip ? ` · ${e.ip}` : ""}
                    {e.request_id ? ` · ${e.request_id}` : ""}
                  </p>
                  {(e.before_state || e.after_state) && (
                    <div className="text-[10px] text-muted-foreground font-mono">
                      {e.before_state && <span>before: {JSON.stringify(e.before_state)} </span>}
                      {e.after_state && <span>→ after: {JSON.stringify(e.after_state)}</span>}
                    </div>
                  )}
                </div>
              ))
            )}
          </div>

          {data && data.pages > 1 && (
            <div className="flex items-center justify-between text-xs text-muted-foreground">
              <span>
                Page {page} of {data.pages} · {data.total} events
              </span>
              <div className="flex gap-2">
                <button
                  disabled={page <= 1}
                  onClick={() => setPage((p) => p - 1)}
                  className="rounded border border-border px-2 py-1 hover:bg-accent disabled:opacity-40"
                >
                  Previous
                </button>
                <button
                  disabled={page >= data.pages}
                  onClick={() => setPage((p) => p + 1)}
                  className="rounded border border-border px-2 py-1 hover:bg-accent disabled:opacity-40"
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
