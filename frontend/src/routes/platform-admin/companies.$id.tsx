import { createFileRoute, Link } from "@tanstack/react-router";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { ArrowLeft, Ban, RefreshCw, Key, Trash2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import {
  AlertDialog, AlertDialogAction, AlertDialogCancel, AlertDialogContent,
  AlertDialogDescription, AlertDialogFooter, AlertDialogHeader, AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import {
  Dialog, DialogContent, DialogHeader, DialogTitle, DialogFooter, DialogDescription,
} from "@/components/ui/dialog";
import { Label } from "@/components/ui/label";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { toast } from "sonner";
import { adminApi, getAdminErrorMessage } from "@/lib/api/adminClient";
import { CompanyStatusBadge } from "@/dashboards/admin/components/companies/CompanyStatusBadge";
import { CompanyLimitsPanel } from "@/dashboards/admin/components/companies/CompanyLimitsPanel";

export const Route = createFileRoute("/platform-admin/companies/$id")({
  head: () => ({ meta: [{ title: "Company Detail — RelayAI Admin" }] }),
  component: CompanyDetail,
});

function CompanyDetail() {
  const { id } = Route.useParams();
  const qc = useQueryClient();

  const { data: co, isLoading } = useQuery({
    queryKey: ["platform", "companies", id],
    queryFn: () => adminApi.company(id),
    staleTime: 30_000,
  });

  const { data: keys = [] } = useQuery({
    queryKey: ["platform", "companies", id, "keys"],
    queryFn: () => adminApi.companyKeys(id),
    staleTime: 30_000,
  });

  const { data: auditData } = useQuery({
    queryKey: ["platform", "audit", id],
    queryFn: () => adminApi.audit({ company_id: id, page_size: 10 } as Parameters<typeof adminApi.audit>[0]),
    staleTime: 30_000,
  });

  const { data: plans } = useQuery({
    queryKey: ["platform", "plans"],
    queryFn: adminApi.plans,
    staleTime: 300_000,
  });

  const [suspendOpen, setSuspendOpen] = useState(false);
  const [restoreOpen, setRestoreOpen] = useState(false);
  const [planOpen, setPlanOpen] = useState(false);
  const [revokeKeyId, setRevokeKeyId] = useState<string | null>(null);

  const [reason, setReason] = useState("");
  const [planChoice, setPlanChoice] = useState("");
  const [planReason, setPlanReason] = useState("");
  const [revokeReason, setRevokeReason] = useState("");
  const [acting, setActing] = useState(false);

  async function handleSuspend() {
    if (!reason.trim() || reason.trim().length < 5) return;
    setActing(true);
    try {
      await adminApi.suspend(id, reason.trim());
      toast.success("Company suspended");
      qc.invalidateQueries({ queryKey: ["platform", "companies", id] });
      qc.invalidateQueries({ queryKey: ["platform", "audit", id] });
      setSuspendOpen(false);
      setReason("");
    } catch (err) { toast.error(getAdminErrorMessage(err)); }
    finally { setActing(false); }
  }

  async function handleRestore() {
    if (!reason.trim() || reason.trim().length < 5) return;
    setActing(true);
    try {
      await adminApi.restore(id, reason.trim());
      toast.success("Company restored");
      qc.invalidateQueries({ queryKey: ["platform", "companies", id] });
      qc.invalidateQueries({ queryKey: ["platform", "audit", id] });
      setRestoreOpen(false);
      setReason("");
    } catch (err) { toast.error(getAdminErrorMessage(err)); }
    finally { setActing(false); }
  }

  async function handlePlanChange() {
    if (!planChoice || !planReason.trim() || planReason.trim().length < 5) return;
    setActing(true);
    try {
      await adminApi.assignPlan(id, planChoice, planReason.trim());
      toast.success(`Plan changed to ${planChoice}`);
      qc.invalidateQueries({ queryKey: ["platform", "companies", id] });
      qc.invalidateQueries({ queryKey: ["platform", "audit", id] });
      setPlanOpen(false);
      setPlanChoice("");
      setPlanReason("");
    } catch (err) { toast.error(getAdminErrorMessage(err)); }
    finally { setActing(false); }
  }

  async function handleRevokeKey() {
    if (!revokeKeyId || !revokeReason.trim() || revokeReason.trim().length < 5) return;
    setActing(true);
    try {
      await adminApi.revokeKey(id, revokeKeyId, revokeReason.trim());
      toast.success("API key revoked");
      qc.invalidateQueries({ queryKey: ["platform", "companies", id, "keys"] });
      qc.invalidateQueries({ queryKey: ["platform", "audit", id] });
      setRevokeKeyId(null);
      setRevokeReason("");
    } catch (err) { toast.error(getAdminErrorMessage(err)); }
    finally { setActing(false); }
  }

  if (isLoading) {
    return (
      <div className="px-4 md:px-8 py-6 space-y-4 max-w-5xl mx-auto">
        <Skeleton className="h-6 w-48" />
        <Skeleton className="h-32 w-full rounded-xl" />
        <Skeleton className="h-48 w-full rounded-xl" />
      </div>
    );
  }

  if (!co) return <div className="px-4 md:px-8 py-6 text-sm text-muted-foreground">Company not found.</div>;

  return (
    <div className="px-4 md:px-8 py-6 space-y-6 max-w-5xl mx-auto">
      <div className="flex items-center gap-3">
        <Link to="/platform-admin/companies" className="text-muted-foreground hover:text-foreground">
          <ArrowLeft className="h-4 w-4" />
        </Link>
        <h1 className="text-xl font-semibold">{co.name}</h1>
        <CompanyStatusBadge status={co.status} />
      </div>

      {/* Identity & actions */}
      <div className="rounded-xl border border-border bg-card p-4 space-y-4">
        <div className="grid grid-cols-2 md:grid-cols-4 gap-4 text-sm">
          <div><div className="text-xs text-muted-foreground">Company ID</div><div className="font-mono text-xs mt-0.5">{co.id}</div></div>
          <div><div className="text-xs text-muted-foreground">Slug</div><div className="font-mono text-xs mt-0.5">{co.slug}</div></div>
          <div><div className="text-xs text-muted-foreground">Plan</div><div className="capitalize mt-0.5">{co.plan}</div></div>
          <div><div className="text-xs text-muted-foreground">Created</div><div className="mt-0.5">{new Date(co.created_at).toLocaleDateString()}</div></div>
        </div>

        {co.suspended_reason && (
          <div className="rounded-md bg-destructive/5 border border-destructive/20 px-3 py-2 text-xs text-destructive">
            <strong>Suspended:</strong> {co.suspended_reason}
          </div>
        )}

        <div className="flex flex-wrap gap-2">
          {co.status === "active" ? (
            <Button size="sm" variant="destructive" onClick={() => { setReason(""); setSuspendOpen(true); }}>
              <Ban className="h-3.5 w-3.5 mr-1.5" />Suspend
            </Button>
          ) : (
            <Button size="sm" variant="outline" onClick={() => { setReason(""); setRestoreOpen(true); }}>
              <RefreshCw className="h-3.5 w-3.5 mr-1.5" />Restore
            </Button>
          )}
          <Button size="sm" variant="outline" onClick={() => { setPlanChoice(co.plan); setPlanReason(""); setPlanOpen(true); }}>
            Change plan
          </Button>
        </div>
      </div>

      <CompanyLimitsPanel company={co} />

      {/* Stats */}
      <div className="grid grid-cols-2 md:grid-cols-4 gap-4">
        {[
          { label: "API requests (month)", value: co.usage_this_month.api_requests.toLocaleString() },
          { label: "AI runs (month)", value: co.usage_this_month.ai_runs.toLocaleString() },
          { label: "API keys", value: `${co.api_keys.active} active / ${co.api_keys.total} total` },
          { label: "Knowledge docs", value: co.knowledge_documents },
        ].map((s) => (
          <div key={s.label} className="rounded-lg border border-border bg-card p-3">
            <div className="text-xs text-muted-foreground">{s.label}</div>
            <div className="text-lg font-semibold mt-0.5">{s.value}</div>
          </div>
        ))}
      </div>

      <Tabs defaultValue="keys">
        <TabsList>
          <TabsTrigger value="keys">API Keys</TabsTrigger>
          <TabsTrigger value="requests">Request summary</TabsTrigger>
          <TabsTrigger value="audit">Audit</TabsTrigger>
        </TabsList>

        <TabsContent value="keys" className="mt-4">
          {keys.length === 0 ? (
            <p className="text-sm text-muted-foreground">No API keys.</p>
          ) : (
            <div className="rounded-lg border border-border divide-y divide-border">
              {keys.map((k) => (
                <div key={k.id} className="flex items-center gap-3 px-4 py-3 text-xs">
                  <Key className="h-3.5 w-3.5 text-muted-foreground shrink-0" />
                  <code className="bg-muted rounded px-1.5 py-0.5">{k.key_prefix}…</code>
                  <span className="flex-1 truncate">{k.name}</span>
                  <span className={`rounded px-1.5 py-0.5 text-[10px] ${k.revoked_at ? "bg-red-100 text-red-700" : k.is_active ? "bg-green-100 text-green-700" : "bg-muted text-muted-foreground"}`}>
                    {k.revoked_at ? "revoked" : k.is_active ? "active" : "inactive"}
                  </span>
                  {!k.revoked_at && (
                    <Button size="icon" variant="ghost" className="h-6 w-6 text-muted-foreground hover:text-destructive"
                      onClick={() => { setRevokeKeyId(k.id); setRevokeReason(""); }}
                      title="Emergency revoke">
                      <Trash2 className="h-3.5 w-3.5" />
                    </Button>
                  )}
                </div>
              ))}
            </div>
          )}
        </TabsContent>

        <TabsContent value="requests" className="mt-4">
          {co.request_summary_30d ? (
            <div className="space-y-3">
              <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
                {[
                  { label: "Total (30d)", value: co.request_summary_30d.total_requests.toLocaleString() },
                  { label: "Success", value: co.request_summary_30d.success_count.toLocaleString() },
                  { label: "4xx errors", value: co.request_summary_30d.error_4xx.toLocaleString() },
                  { label: "Avg latency", value: co.request_summary_30d.avg_latency_ms != null ? `${co.request_summary_30d.avg_latency_ms}ms` : "—" },
                ].map(s => (
                  <div key={s.label} className="rounded-lg border border-border bg-card p-3 text-xs">
                    <div className="text-muted-foreground">{s.label}</div>
                    <div className="font-semibold mt-0.5 text-sm">{s.value}</div>
                  </div>
                ))}
              </div>
              {co.request_summary_30d.top_routes.length > 0 && (
                <div className="rounded-lg border border-border overflow-hidden">
                  <div className="px-4 py-2.5 text-xs font-medium text-muted-foreground border-b border-border bg-muted/40">Top routes</div>
                  <div className="divide-y divide-border">
                    {co.request_summary_30d.top_routes.map((r, i) => (
                      <div key={i} className="flex items-center gap-3 px-4 py-2 text-xs">
                        <code className="bg-muted rounded px-1 py-0.5 text-[10px]">{r.method}</code>
                        <code className="flex-1 truncate">{r.path}</code>
                        <span className="text-muted-foreground">{r.count.toLocaleString()}</span>
                      </div>
                    ))}
                  </div>
                </div>
              )}
            </div>
          ) : <p className="text-sm text-muted-foreground">No request data.</p>}
        </TabsContent>

        <TabsContent value="audit" className="mt-4">
          {(auditData?.items ?? []).length === 0 ? (
            <p className="text-sm text-muted-foreground">No audit events for this company.</p>
          ) : (
            <div className="rounded-lg border border-border divide-y divide-border">
              {auditData!.items.map((e) => (
                <div key={e.id} className="px-4 py-3 text-xs">
                  <div className="flex items-center gap-2">
                    <code className="bg-muted rounded px-1.5 py-0.5">{e.action}</code>
                    <span className="text-muted-foreground">{new Date(e.created_at).toLocaleString()}</span>
                  </div>
                  {e.reason && <div className="mt-1 text-muted-foreground">{e.reason}</div>}
                </div>
              ))}
            </div>
          )}
        </TabsContent>
      </Tabs>

      {/* Suspend dialog */}
      <AlertDialog open={suspendOpen} onOpenChange={setSuspendOpen}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>Suspend {co.name}?</AlertDialogTitle>
            <AlertDialogDescription>
              The company's portal access and API key requests will be blocked. Their data is preserved.
              Enter a reason (required for audit trail).
            </AlertDialogDescription>
          </AlertDialogHeader>
          <Textarea
            placeholder="Reason for suspension (required, min 5 chars)"
            value={reason}
            onChange={(e) => setReason(e.target.value)}
            className="mt-2"
            rows={3}
          />
          <AlertDialogFooter>
            <AlertDialogCancel>Cancel</AlertDialogCancel>
            <AlertDialogAction
              className="bg-destructive text-destructive-foreground hover:bg-destructive/90"
              onClick={handleSuspend}
              disabled={acting || reason.trim().length < 5}
            >
              {acting ? "Suspending…" : "Suspend company"}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>

      {/* Restore dialog */}
      <AlertDialog open={restoreOpen} onOpenChange={setRestoreOpen}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>Restore {co.name}?</AlertDialogTitle>
            <AlertDialogDescription>Company portal and API access will be re-enabled.</AlertDialogDescription>
          </AlertDialogHeader>
          <Textarea
            placeholder="Reason for restoration (required)"
            value={reason}
            onChange={(e) => setReason(e.target.value)}
            className="mt-2"
            rows={2}
          />
          <AlertDialogFooter>
            <AlertDialogCancel>Cancel</AlertDialogCancel>
            <AlertDialogAction onClick={handleRestore} disabled={acting || reason.trim().length < 5}>
              {acting ? "Restoring…" : "Restore company"}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>

      {/* Plan change dialog */}
      <Dialog open={planOpen} onOpenChange={setPlanOpen}>
        <DialogContent className="sm:max-w-sm">
          <DialogHeader>
            <DialogTitle>Change plan — {co.name}</DialogTitle>
            <DialogDescription>
              Current plan: <strong>{co.plan}</strong>
              {co.limits.plan_assignable ? "" : " (legacy)"}. Platform overrides are reset to the
              new plan's defaults.
            </DialogDescription>
          </DialogHeader>
          <div className="space-y-3">
            <div className="space-y-1.5">
              <Label>New plan</Label>
              <Select value={planChoice} onValueChange={setPlanChoice}>
                <SelectTrigger><SelectValue placeholder="Select plan" /></SelectTrigger>
                <SelectContent>
                  {(plans ?? [])
                    .filter((p) => p.assignable)
                    .map((p) => (
                      <SelectItem key={p.id} value={p.id} className="capitalize">
                        {p.id}
                      </SelectItem>
                    ))}
                </SelectContent>
              </Select>
            </div>
            <div className="space-y-1.5">
              <Label>Reason</Label>
              <Input placeholder="Reason for plan change (required)" value={planReason} onChange={(e) => setPlanReason(e.target.value)} />
            </div>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setPlanOpen(false)}>Cancel</Button>
            <Button onClick={handlePlanChange} disabled={acting || !planChoice || planReason.trim().length < 5}>
              {acting ? "Saving…" : "Change plan"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Key revoke dialog */}
      <AlertDialog open={Boolean(revokeKeyId)} onOpenChange={(v) => !v && setRevokeKeyId(null)}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>Emergency key revocation</AlertDialogTitle>
            <AlertDialogDescription>
              This key will stop working immediately. Enter a reason — this is recorded in the audit trail.
            </AlertDialogDescription>
          </AlertDialogHeader>
          <Textarea
            placeholder="Reason for revocation (required)"
            value={revokeReason}
            onChange={(e) => setRevokeReason(e.target.value)}
            className="mt-2"
            rows={2}
          />
          <AlertDialogFooter>
            <AlertDialogCancel>Cancel</AlertDialogCancel>
            <AlertDialogAction
              className="bg-destructive text-destructive-foreground hover:bg-destructive/90"
              onClick={handleRevokeKey}
              disabled={acting || revokeReason.trim().length < 5}
            >
              {acting ? "Revoking…" : "Revoke key"}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  );
}
