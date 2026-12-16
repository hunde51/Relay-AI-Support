import { createFileRoute } from "@tanstack/react-router";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { CheckSquare } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import { adminApi, getAdminErrorMessage, type PlatformApproval } from "@/lib/api/adminClient";
import { usePlatformMe } from "@/dashboards/admin/hooks/usePlatformMe";
import { ReasonDialog } from "@/dashboards/admin/components/ReasonDialog";

export const Route = createFileRoute("/platform-admin/approvals")({
  head: () => ({ meta: [{ title: "Approvals — RelayAI Admin" }] }),
  component: ApprovalsPage,
});

const ACTION_LABELS: Record<string, string> = {
  "company.finalize_closure": "Final closure now",
  "company.force_owner_reassign": "Forced owner reassignment",
  "admin.grant_superadmin": "Grant superadmin",
};

/**
 * Doc 20: two-person rule. Pending requests need another active superadmin within 24 h; with a
 * single superadmin the action is scheduled 24 h ahead and can be canceled until then.
 */
function ApprovalsPage() {
  const qc = useQueryClient();
  const { data: me } = usePlatformMe();
  const [status, setStatus] = useState("open");
  const [deciding, setDeciding] = useState<{
    approval: PlatformApproval;
    kind: "reject" | "cancel";
  } | null>(null);
  const { data, isLoading } = useQuery({
    queryKey: ["platform", "approvals", status],
    queryFn: () => adminApi.approvals(status === "all" ? undefined : status),
  });

  function refresh() {
    qc.invalidateQueries({ queryKey: ["platform", "approvals"] });
    qc.invalidateQueries({ queryKey: ["platform", "admins"] });
    qc.invalidateQueries({ queryKey: ["platform", "companies"] });
  }

  async function approve(a: PlatformApproval) {
    try {
      await adminApi.approve(a.id);
      toast.success("Approved and executed");
      refresh();
    } catch (err) {
      toast.error(getAdminErrorMessage(err));
    }
  }

  async function decide(reason: string) {
    if (!deciding) return;
    try {
      if (deciding.kind === "reject") await adminApi.reject(deciding.approval.id, reason);
      else await adminApi.cancelApproval(deciding.approval.id, reason);
      toast.success(deciding.kind === "reject" ? "Rejected" : "Canceled");
      setDeciding(null);
      refresh();
    } catch (err) {
      toast.error(getAdminErrorMessage(err));
    }
  }

  return (
    <div className="px-4 md:px-8 py-6 space-y-6 max-w-5xl mx-auto">
      <header className="flex items-start justify-between gap-4">
        <div>
          <h1 className="text-xl md:text-2xl font-semibold tracking-tight flex items-center gap-2">
            <CheckSquare className="h-5 w-5 text-muted-foreground" />
            Approvals
          </h1>
          <p className="text-sm text-muted-foreground mt-1">
            Final closure, forced owner reassignment and superadmin grants need a second superadmin.
          </p>
        </div>
        <Select value={status} onValueChange={setStatus}>
          <SelectTrigger className="h-8 w-36 text-xs">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="open">Open</SelectItem>
            <SelectItem value="executed">Executed</SelectItem>
            <SelectItem value="rejected">Rejected</SelectItem>
            <SelectItem value="canceled">Canceled</SelectItem>
            <SelectItem value="expired">Expired</SelectItem>
            <SelectItem value="failed">Failed</SelectItem>
            <SelectItem value="all">All</SelectItem>
          </SelectContent>
        </Select>
      </header>

      {isLoading ? (
        <Skeleton className="h-40 w-full rounded-xl" />
      ) : (data?.items ?? []).length === 0 ? (
        <p className="text-sm text-muted-foreground">No requests.</p>
      ) : (
        <div className="rounded-lg border border-border divide-y divide-border">
          {data!.items.map((a) => {
            const mine = a.requested_by === me?.admin_id;
            return (
              <div key={a.id} className="px-4 py-3 space-y-1.5 text-sm">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="font-medium">{ACTION_LABELS[a.action] ?? a.action}</span>
                  <code className="text-xs bg-muted rounded px-1.5 py-0.5">
                    {a.target_type} {a.target_id}
                  </code>
                  <span className="ml-auto rounded bg-muted px-1.5 py-0.5 text-xs">{a.status}</span>
                </div>
                <p className="text-xs text-muted-foreground">{a.reason}</p>
                <p className="text-xs text-muted-foreground">
                  {a.mode === "approval"
                    ? `Needs another superadmin before ${a.expires_at ? new Date(a.expires_at).toLocaleString() : "—"}`
                    : `Runs automatically at ${a.execute_after ? new Date(a.execute_after).toLocaleString() : "—"}`}
                  {mine ? " · requested by you" : ""}
                </p>
                {(a.status === "pending" || a.status === "scheduled") && (
                  <div className="flex gap-2 pt-1">
                    {a.status === "pending" && !mine && (
                      <Button size="sm" onClick={() => approve(a)}>
                        Approve and run
                      </Button>
                    )}
                    {a.status === "pending" && (
                      <Button
                        size="sm"
                        variant="outline"
                        onClick={() => setDeciding({ approval: a, kind: "reject" })}
                      >
                        Reject
                      </Button>
                    )}
                    <Button
                      size="sm"
                      variant="ghost"
                      onClick={() => setDeciding({ approval: a, kind: "cancel" })}
                    >
                      Cancel
                    </Button>
                  </div>
                )}
              </div>
            );
          })}
        </div>
      )}

      <ReasonDialog
        open={deciding !== null}
        title={deciding?.kind === "reject" ? "Reject request" : "Cancel request"}
        confirmLabel={deciding?.kind === "reject" ? "Reject" : "Cancel request"}
        destructive
        onConfirm={decide}
        onClose={() => setDeciding(null)}
      />
    </div>
  );
}
