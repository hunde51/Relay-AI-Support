import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { CreditCard } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { adminApi, getAdminErrorMessage, type AdminCompanyDetail } from "@/lib/api/adminClient";

type Action = "source" | "grace" | "sync" | null;

function day(value: string | null | undefined) {
  return value ? new Date(value.endsWith("Z") ? value : `${value}Z`).toLocaleString() : "—";
}

const STATE_CLASS: Record<string, string> = {
  warning: "text-amber-600",
  reached: "text-destructive",
  over: "text-destructive font-medium",
};

/**
 * Billing of one company (doc 19): billing source (manual | stripe), Stripe subscription state,
 * grace extension, sync from Stripe, usage against every limit and this company's Stripe events.
 * Every change asks for a reason and is written to the platform audit log.
 */
export function CompanyBillingPanel({ company }: { company: AdminCompanyDetail }) {
  const qc = useQueryClient();
  const [action, setAction] = useState<Action>(null);
  const [reason, setReason] = useState("");
  const [graceUntil, setGraceUntil] = useState("");
  const [saving, setSaving] = useState(false);
  const billing = company.billing;
  const usage = company.usage_limits;

  const { data: events } = useQuery({
    queryKey: ["platform", "stripe-events", company.id],
    queryFn: () => adminApi.stripeEvents({ company_id: company.id }),
    enabled: billing?.billing_mode === "stripe",
    staleTime: 30_000,
  });

  if (!billing) return null;
  const nextSource = billing.billing_source === "stripe" ? "manual" : "stripe";

  function openAction(a: Action) {
    setReason("");
    setGraceUntil("");
    setAction(a);
  }

  async function submit() {
    setSaving(true);
    try {
      if (action === "source") {
        await adminApi.setBillingSource(company.id, nextSource, reason);
        toast.success(`Billing source set to ${nextSource}`);
      } else if (action === "grace") {
        await adminApi.extendGrace(company.id, new Date(graceUntil).toISOString(), reason);
        toast.success("Grace period extended");
      } else if (action === "sync") {
        const r = await adminApi.syncBilling(company.id, reason);
        toast.success(r.changed ? "Updated from Stripe" : "Already in sync with Stripe");
      }
      setAction(null);
      await qc.invalidateQueries({ queryKey: ["platform", "companies", company.id] });
      await qc.invalidateQueries({ queryKey: ["platform", "stripe-events", company.id] });
    } catch (err) {
      toast.error(getAdminErrorMessage(err));
    } finally {
      setSaving(false);
    }
  }

  const stripeMode = billing.billing_mode === "stripe";
  const valid = reason.trim().length >= 10 && (action !== "grace" || graceUntil !== "");

  return (
    <div className="rounded-xl border border-border bg-card p-4 space-y-4">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="text-sm">
          <div className="font-semibold flex items-center gap-1.5">
            <CreditCard className="h-4 w-4 text-muted-foreground" />
            Billing
          </div>
          <div className="text-xs text-muted-foreground mt-0.5">
            Mode {billing.billing_mode} · source <strong>{billing.billing_source}</strong>
            {billing.billing_source === "manual"
              ? " (only the platform changes the plan; Stripe events are ignored)"
              : " (Stripe drives the plan)"}
          </div>
          {billing.billing_source === "stripe" && (
            <div className="text-xs text-muted-foreground mt-0.5">
              Subscription {billing.subscription_status ?? "—"} · period ends{" "}
              {day(billing.current_period_end)}
              {billing.trial_end ? ` · trial ends ${day(billing.trial_end)}` : ""}
              {billing.stripe_customer_linked ? "" : " · no Stripe customer linked"}
            </div>
          )}
          {billing.grace_until && (
            <div className="text-xs text-amber-600 mt-0.5">
              In grace until {day(billing.grace_until)} (then Starter)
            </div>
          )}
        </div>
        <div className="flex flex-wrap gap-2">
          <Button size="sm" variant="outline" onClick={() => openAction("source")}>
            Switch to {nextSource}
          </Button>
          {billing.subscription_status === "past_due" && (
            <Button size="sm" variant="outline" onClick={() => openAction("grace")}>
              Extend grace
            </Button>
          )}
          {stripeMode && billing.stripe_customer_linked && (
            <Button size="sm" variant="outline" onClick={() => openAction("sync")}>
              Sync from Stripe
            </Button>
          )}
        </div>
      </div>

      {usage && (
        <div className="overflow-x-auto">
          <table className="w-full text-xs">
            <caption className="text-left text-muted-foreground pb-1">
              Usage {usage.period}
              {usage.blocked_emails > 0
                ? ` · ${usage.blocked_emails} emails waiting (ticket limit)`
                : ""}
            </caption>
            <thead className="text-muted-foreground text-left">
              <tr>
                <th className="py-1 font-medium">Metric</th>
                <th className="py-1 font-medium">Used</th>
                <th className="py-1 font-medium">Effective</th>
                <th className="py-1 font-medium">Entitlement</th>
                <th className="py-1 font-medium">Company cap</th>
                <th className="py-1 font-medium">State</th>
              </tr>
            </thead>
            <tbody>
              {usage.items.map((i) => (
                <tr key={i.metric} className="border-t border-border">
                  <td className="py-1">{i.metric}</td>
                  <td className="py-1 font-mono">
                    {i.used == null ? "—" : i.used.toLocaleString()}
                  </td>
                  <td className="py-1 font-mono">
                    {i.limit == null ? "unlimited" : i.limit.toLocaleString()}
                  </td>
                  <td className="py-1 font-mono">
                    {i.entitlement == null ? "unlimited" : i.entitlement.toLocaleString()}
                  </td>
                  <td className="py-1 font-mono">{i.cap == null ? "—" : i.cap.toLocaleString()}</td>
                  <td className={`py-1 ${STATE_CLASS[i.state ?? ""] ?? "text-muted-foreground"}`}>
                    {i.percent != null ? `${i.state} (${i.percent}%)` : i.state}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {stripeMode && events && events.items.length > 0 && (
        <div className="overflow-x-auto">
          <table className="w-full text-xs">
            <caption className="text-left text-muted-foreground pb-1">Recent Stripe events</caption>
            <tbody>
              {events.items.slice(0, 10).map((e) => (
                <tr key={e.event_id} className="border-t border-border">
                  <td className="py-1 font-mono">{e.type}</td>
                  <td className={`py-1 ${e.status === "failed" ? "text-destructive" : ""}`}>
                    {e.status}
                    {e.error_code ? ` (${e.error_code})` : ""}
                  </td>
                  <td className="py-1 text-muted-foreground">{day(e.received_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      <Dialog open={action !== null} onOpenChange={(o) => !o && setAction(null)}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>
              {action === "source"
                ? `Switch billing source to ${nextSource}`
                : action === "grace"
                  ? "Extend the grace period"
                  : "Sync from Stripe"}
            </DialogTitle>
            <DialogDescription>
              {action === "source"
                ? nextSource === "manual"
                  ? "The plan stays as it is and Stripe events stop changing it."
                  : "Stripe events will drive the plan from now on (the next event or a sync applies it)."
                : action === "grace"
                  ? "The plan stays until this date (at most 90 days from now); then the company moves to Starter."
                  : "Reads the subscription from Stripe and applies its plan and status."}
            </DialogDescription>
          </DialogHeader>
          <div className="space-y-3">
            {action === "grace" && (
              <div className="space-y-1">
                <Label htmlFor="grace-until">Grace until</Label>
                <Input
                  id="grace-until"
                  type="datetime-local"
                  value={graceUntil}
                  onChange={(e) => setGraceUntil(e.target.value)}
                />
              </div>
            )}
            <div className="space-y-1">
              <Label htmlFor="billing-reason">Reason (audited, at least 5 characters)</Label>
              <Input
                id="billing-reason"
                value={reason}
                onChange={(e) => setReason(e.target.value)}
              />
            </div>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setAction(null)}>
              Cancel
            </Button>
            <Button disabled={!valid || saving} onClick={submit}>
              {saving ? "Saving…" : "Confirm"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
