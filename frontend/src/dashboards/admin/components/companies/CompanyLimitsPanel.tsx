import { useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { Crown } from "lucide-react";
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
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import {
  adminApi,
  getAdminErrorMessage,
  type AdminCompanyDetail,
  type PlanLimitKey,
} from "@/lib/api/adminClient";

const ROWS: [PlanLimitKey, string][] = [
  ["max_members", "Seats"],
  ["monthly_ticket_limit", "Tickets / month"],
  ["monthly_api_request_limit", "API requests / month"],
  ["api_rate_limit", "API rate limit / min"],
  ["max_knowledge_docs", "Knowledge docs"],
];

function show(v: number | null | undefined) {
  return v == null ? "unlimited" : v.toLocaleString();
}

/** Entitlements, platform overrides, company caps, seats and the owner of one company (doc 18). */
export function CompanyLimitsPanel({ company }: { company: AdminCompanyDetail }) {
  const qc = useQueryClient();
  const [limitsOpen, setLimitsOpen] = useState(false);
  const [ownerOpen, setOwnerOpen] = useState(false);
  const owner = company.admins.find((a) => a.id === company.owner_user_id);
  const refresh = () => qc.invalidateQueries({ queryKey: ["platform", "companies", company.id] });

  return (
    <div className="rounded-xl border border-border bg-card p-4 space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="text-sm">
          <div className="font-semibold">Limits &amp; owner</div>
          <div className="text-xs text-muted-foreground flex items-center gap-1 mt-0.5">
            <Crown className="h-3.5 w-3.5 text-amber-500" />
            {owner
              ? `${owner.name} (${owner.email})`
              : "No owner — use recover-admin, then set an owner"}
          </div>
          <div className="text-xs text-muted-foreground mt-0.5">
            Seats: {company.seats.used} / {show(company.seats.limit)} ({company.seats.members}{" "}
            members, {company.seats.pending_invitations} pending invitations)
          </div>
        </div>
        <div className="flex gap-2">
          <Button size="sm" variant="outline" onClick={() => setLimitsOpen(true)}>
            Edit limits
          </Button>
          <Button size="sm" variant="outline" onClick={() => setOwnerOpen(true)}>
            Reassign owner
          </Button>
        </div>
      </div>
      <div className="overflow-x-auto">
        <table className="w-full text-xs">
          <thead className="text-muted-foreground text-left">
            <tr>
              <th className="py-1 font-medium">Limit</th>
              <th className="py-1 font-medium">Plan default</th>
              <th className="py-1 font-medium">Override</th>
              <th className="py-1 font-medium">Entitlement</th>
              <th className="py-1 font-medium">Company cap</th>
              <th className="py-1 font-medium">In effect</th>
            </tr>
          </thead>
          <tbody>
            {ROWS.map(([key, label]) => (
              <tr key={key} className="border-t border-border">
                <td className="py-1.5">{label}</td>
                <td className="py-1.5 font-mono">{show(company.limits.plan_defaults[key])}</td>
                <td className="py-1.5 font-mono">
                  {company.limits.overrides[key] == null
                    ? "—"
                    : show(company.limits.overrides[key])}
                </td>
                <td className="py-1.5 font-mono">{show(company.limits.entitlements[key])}</td>
                <td className="py-1.5 font-mono">{company.limits.self_limits[key] ?? "—"}</td>
                <td className="py-1.5 font-mono">{show(company.limits.effective[key])}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {limitsOpen && (
        <LimitsDialog company={company} onClose={() => setLimitsOpen(false)} onSaved={refresh} />
      )}
      {ownerOpen && (
        <OwnerDialog company={company} onClose={() => setOwnerOpen(false)} onSaved={refresh} />
      )}
    </div>
  );
}

function LimitsDialog({
  company,
  onClose,
  onSaved,
}: {
  company: AdminCompanyDetail;
  onClose: () => void;
  onSaved: () => void;
}) {
  const [values, setValues] = useState<Record<PlanLimitKey, string>>(
    () =>
      Object.fromEntries(
        ROWS.map(([k]) => [
          k,
          company.limits.overrides[k] == null ? "" : String(company.limits.overrides[k]),
        ]),
      ) as Record<PlanLimitKey, string>,
  );
  const [reason, setReason] = useState("");
  const [saving, setSaving] = useState(false);

  async function save() {
    const limits: Partial<Record<PlanLimitKey, number | null>> = {};
    for (const [key] of ROWS) {
      const raw = values[key].trim();
      const value = raw === "" ? null : Number(raw);
      if (value !== null && (!Number.isInteger(value) || value < 1)) {
        toast.error("Limits are whole numbers of at least 1, or empty for the plan default.");
        return;
      }
      if (value !== company.limits.overrides[key]) limits[key] = value;
    }
    if (Object.keys(limits).length === 0) {
      onClose();
      return;
    }
    setSaving(true);
    try {
      await adminApi.setLimits(company.id, limits, reason.trim());
      toast.success("Limits updated");
      onSaved();
      onClose();
    } catch (err) {
      toast.error(getAdminErrorMessage(err));
    } finally {
      setSaving(false);
    }
  }

  return (
    <Dialog open onOpenChange={(v) => !v && onClose()}>
      <DialogContent className="sm:max-w-md">
        <DialogHeader>
          <DialogTitle>Limits — {company.name}</DialogTitle>
          <DialogDescription>
            Overrides replace the {company.plan} plan defaults. Leave empty to use the default.
            Lowering a limit below current usage blocks new usage but removes nothing.
          </DialogDescription>
        </DialogHeader>
        <div className="space-y-2">
          {ROWS.map(([key, label]) => (
            <div key={key} className="grid grid-cols-2 items-center gap-2">
              <Label className="text-xs">
                {label}
                <span className="block text-muted-foreground font-normal">
                  default {show(company.limits.plan_defaults[key])}
                </span>
              </Label>
              <Input
                className="h-8 text-xs"
                inputMode="numeric"
                placeholder="plan default"
                value={values[key]}
                onChange={(e) => setValues((v) => ({ ...v, [key]: e.target.value }))}
              />
            </div>
          ))}
          <Input
            placeholder="Reason (required, at least 5 characters)"
            value={reason}
            onChange={(e) => setReason(e.target.value)}
          />
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={onClose}>
            Cancel
          </Button>
          <Button onClick={save} disabled={saving || reason.trim().length < 5}>
            {saving ? "Saving…" : "Save limits"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function OwnerDialog({
  company,
  onClose,
  onSaved,
}: {
  company: AdminCompanyDetail;
  onClose: () => void;
  onSaved: () => void;
}) {
  const candidates = company.admins.filter(
    (a) => a.status === "active" && a.id !== company.owner_user_id,
  );
  const [userId, setUserId] = useState("");
  const [reason, setReason] = useState("");
  const [saving, setSaving] = useState(false);

  async function save() {
    setSaving(true);
    try {
      await adminApi.setOwner(company.id, userId, reason.trim());
      toast.success("Owner reassigned");
      onSaved();
      onClose();
    } catch (err) {
      toast.error(getAdminErrorMessage(err));
    } finally {
      setSaving(false);
    }
  }

  return (
    <Dialog open onOpenChange={(v) => !v && onClose()}>
      <DialogContent className="sm:max-w-md">
        <DialogHeader>
          <DialogTitle>Reassign owner — {company.name}</DialogTitle>
          <DialogDescription>
            Rescue only (for example the owner left and can't transfer ownership). The new owner
            must be an active admin of the company; they are told by email. Recorded in the platform
            audit trail.
          </DialogDescription>
        </DialogHeader>
        <div className="space-y-3">
          {candidates.length === 0 ? (
            <p className="text-xs text-muted-foreground">
              No other active admin. Use recover-admin on a member first.
            </p>
          ) : (
            <Select value={userId} onValueChange={setUserId}>
              <SelectTrigger>
                <SelectValue placeholder="Choose an admin" />
              </SelectTrigger>
              <SelectContent>
                {candidates.map((a) => (
                  <SelectItem key={a.id} value={a.id}>
                    {a.name} ({a.email})
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          )}
          <Input
            placeholder="Reason (required, at least 5 characters)"
            value={reason}
            onChange={(e) => setReason(e.target.value)}
          />
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={onClose}>
            Cancel
          </Button>
          <Button onClick={save} disabled={saving || !userId || reason.trim().length < 5}>
            {saving ? "Saving…" : "Reassign"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
