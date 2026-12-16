import { useState } from "react";
import { Crown } from "lucide-react";
import { toast } from "sonner";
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
  useCurrentOrganization,
  useOrganizationClosure,
  usePatchPlan,
  usePlanSettings,
  useTeamMembers,
  useTransferOwnership,
} from "@/lib/queries";
import { getApiErrorMessage, type LimitKey } from "@/lib/api/client";
import { OrganizationExport } from "./OrganizationExport";

const LIMITS: { key: LimitKey; label: string; unit: string }[] = [
  { key: "max_members", label: "Seats", unit: "members + pending invitations" },
  { key: "monthly_ticket_limit", label: "Tickets", unit: "per month" },
  { key: "monthly_api_request_limit", label: "API requests", unit: "per month" },
  { key: "monthly_ai_run_limit", label: "AI runs", unit: "per month" },
  { key: "api_rate_limit", label: "API rate limit", unit: "requests / minute" },
  { key: "max_knowledge_docs", label: "Knowledge documents", unit: "documents" },
];

function show(value: number | null | undefined) {
  return value == null ? "unlimited" : value.toLocaleString();
}

/**
 * Plan entitlements (set by RelayAI) vs company caps (set by the owner), ownership transfer and
 * the closure request (doc 18). Non-owners see everything read-only.
 */
export function OrganizationSection() {
  const { data: org } = useCurrentOrganization();
  const { data: plan } = usePlanSettings();
  const isOwner = Boolean(org?.is_owner);
  const patchPlan = usePatchPlan();
  const [drafts, setDrafts] = useState<Partial<Record<LimitKey, string>>>({});
  const [transferOpen, setTransferOpen] = useState(false);
  const [closureOpen, setClosureOpen] = useState(false);
  const closure = useOrganizationClosure();

  async function saveCap(key: LimitKey) {
    const raw = (drafts[key] ?? "").trim();
    const value = raw === "" ? null : Number(raw);
    if (value !== null && (!Number.isInteger(value) || value < 1)) {
      toast.error("Enter a whole number of at least 1, or leave it empty for no cap.");
      return;
    }
    try {
      await patchPlan.mutateAsync({ [key]: value });
      toast.success(value === null ? "Cap removed" : "Cap saved");
      setDrafts((d) => ({ ...d, [key]: undefined }));
    } catch (err) {
      toast.error(getApiErrorMessage(err));
    }
  }

  async function cancelClosure() {
    try {
      await closure.mutateAsync(null);
      toast.success("Closure request cancelled");
    } catch (err) {
      toast.error(getApiErrorMessage(err));
    }
  }

  if (!org || !plan) return <div className="px-5 py-4 text-xs text-muted-foreground">Loading…</div>;

  return (
    <>
      <div className="px-5 py-3 text-sm flex flex-wrap items-center justify-between gap-2">
        <div>
          <span className="text-muted-foreground">Plan </span>
          <span className="font-medium capitalize">{plan.plan}</span>
          {!plan.plan_assignable && (
            <span className="ml-2 text-xs text-muted-foreground">(legacy plan)</span>
          )}
          <p className="text-xs text-muted-foreground">
            Your plan and its limits are set by RelayAI. {isOwner ? "As owner you" : "The owner"}{" "}
            can set lower caps for the company.
          </p>
        </div>
        <div className="text-xs text-muted-foreground flex items-center gap-1">
          <Crown className="h-3.5 w-3.5 text-amber-500" />
          {isOwner ? "You are the owner" : "Only the owner can change caps, ownership or closure"}
        </div>
      </div>

      <div className="px-5 py-3 overflow-x-auto">
        <table className="w-full text-xs">
          <thead className="text-muted-foreground">
            <tr className="text-left">
              <th className="py-1 font-medium">Limit</th>
              <th className="py-1 font-medium">Plan limit</th>
              <th className="py-1 font-medium">Company cap</th>
              <th className="py-1 font-medium">In effect</th>
            </tr>
          </thead>
          <tbody>
            {LIMITS.map(({ key, label, unit }) => {
              const cap = plan.self_limits[key];
              const draft = drafts[key];
              return (
                <tr key={key} className="border-t border-border">
                  <td className="py-2">
                    {label}
                    <span className="block text-muted-foreground">{unit}</span>
                  </td>
                  <td className="py-2 font-mono">{show(plan.entitlements[key])}</td>
                  <td className="py-2">
                    {isOwner ? (
                      <div className="flex items-center gap-1.5">
                        <Input
                          className="h-7 w-24 text-xs"
                          inputMode="numeric"
                          placeholder="no cap"
                          value={draft ?? (cap != null ? String(cap) : "")}
                          onChange={(e) => setDrafts((d) => ({ ...d, [key]: e.target.value }))}
                        />
                        {draft !== undefined && (
                          <Button
                            size="sm"
                            variant="outline"
                            className="h-7 text-xs"
                            disabled={patchPlan.isPending}
                            onClick={() => saveCap(key)}
                          >
                            Save
                          </Button>
                        )}
                      </div>
                    ) : (
                      <span className="font-mono">{cap != null ? cap.toLocaleString() : "—"}</span>
                    )}
                  </td>
                  <td className="py-2 font-mono">
                    {show(plan.limits[key])}
                    {key === "max_members" && (
                      <span className="block text-muted-foreground font-sans">
                        {plan.seats.used} used
                      </span>
                    )}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>

      {isOwner && (
        <div className="px-5 py-3 text-sm flex flex-wrap items-center justify-between gap-2">
          <div>
            <div className="font-medium">Transfer ownership</div>
            <p className="text-xs text-muted-foreground">
              Hand ownership to another active admin. You stay an admin.
            </p>
          </div>
          <Button size="sm" variant="outline" onClick={() => setTransferOpen(true)}>
            Transfer…
          </Button>
        </div>
      )}

      <OrganizationExport isOwner={isOwner} />

      <div className="px-5 py-3 text-sm flex flex-wrap items-center justify-between gap-2">
        <div>
          <div className="font-medium">Close organization</div>
          <p className="text-xs text-muted-foreground">
            {org.closure_requested_at
              ? `Closure requested on ${new Date(org.closure_requested_at).toLocaleDateString()}. RelayAI will contact the owner; no new members can join meanwhile.`
              : "Ask RelayAI to close this organization. Nothing is deleted until RelayAI processes the request."}
          </p>
        </div>
        {isOwner &&
          (org.closure_requested_at ? (
            <Button
              size="sm"
              variant="outline"
              onClick={cancelClosure}
              disabled={closure.isPending}
            >
              Cancel request
            </Button>
          ) : (
            <Button size="sm" variant="destructive" onClick={() => setClosureOpen(true)}>
              Request closure…
            </Button>
          ))}
      </div>

      {transferOpen && <TransferDialog onClose={() => setTransferOpen(false)} />}
      {closureOpen && <ClosureDialog slug={org.slug} onClose={() => setClosureOpen(false)} />}
    </>
  );
}

function TransferDialog({ onClose }: { onClose: () => void }) {
  const { data: admins } = useTeamMembers({ role: "admin", status: "active", page_size: 100 });
  const transfer = useTransferOwnership();
  const [target, setTarget] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const candidates = (admins?.items ?? []).filter((m) => !m.is_owner);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    try {
      await transfer.mutateAsync({ new_owner_user_id: target, password });
      toast.success("Ownership transferred");
      onClose();
    } catch (err) {
      setError(getApiErrorMessage(err));
    }
  }

  return (
    <Dialog open onOpenChange={(v) => !v && onClose()}>
      <DialogContent className="sm:max-w-sm">
        <DialogHeader>
          <DialogTitle>Transfer ownership</DialogTitle>
          <DialogDescription>
            The new owner must be an active admin. Both of you are told by email. This can only be
            undone by the new owner.
          </DialogDescription>
        </DialogHeader>
        <form onSubmit={submit} className="space-y-4">
          <div className="space-y-1.5">
            <Label>New owner</Label>
            {candidates.length === 0 ? (
              <p className="text-xs text-muted-foreground">
                There is no other active admin. Make someone admin on the Team page first.
              </p>
            ) : (
              <Select value={target} onValueChange={setTarget}>
                <SelectTrigger>
                  <SelectValue placeholder="Choose an admin" />
                </SelectTrigger>
                <SelectContent>
                  {candidates.map((m) => (
                    <SelectItem key={m.id} value={m.id}>
                      {m.name} ({m.email})
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            )}
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="transfer-password">Your password</Label>
            <Input
              id="transfer-password"
              type="password"
              autoComplete="current-password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
            />
          </div>
          {error && <p className="text-sm text-destructive">{error}</p>}
          <DialogFooter>
            <Button type="button" variant="outline" onClick={onClose}>
              Cancel
            </Button>
            <Button type="submit" disabled={!target || !password || transfer.isPending}>
              {transfer.isPending ? "Transferring…" : "Transfer"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

function ClosureDialog({ slug, onClose }: { slug: string; onClose: () => void }) {
  const closure = useOrganizationClosure();
  const [confirmation, setConfirmation] = useState("");
  const [reason, setReason] = useState("");
  const [error, setError] = useState<string | null>(null);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    try {
      await closure.mutateAsync({ confirmation, reason: reason.trim() || undefined });
      toast.success("Closure requested");
      onClose();
    } catch (err) {
      setError(getApiErrorMessage(err));
    }
  }

  return (
    <Dialog open onOpenChange={(v) => !v && onClose()}>
      <DialogContent className="sm:max-w-sm">
        <DialogHeader>
          <DialogTitle>Request closure</DialogTitle>
          <DialogDescription>
            Type <span className="font-mono">{slug}</span> to confirm. New members can't join while
            the request is pending.
          </DialogDescription>
        </DialogHeader>
        <form onSubmit={submit} className="space-y-3">
          <Input
            value={confirmation}
            onChange={(e) => setConfirmation(e.target.value)}
            placeholder={slug}
          />
          <Input
            value={reason}
            onChange={(e) => setReason(e.target.value)}
            placeholder="Reason (optional)"
            maxLength={500}
          />
          {error && <p className="text-sm text-destructive">{error}</p>}
          <DialogFooter>
            <Button type="button" variant="outline" onClick={onClose}>
              Cancel
            </Button>
            <Button
              type="submit"
              variant="destructive"
              disabled={confirmation.trim() !== slug || closure.isPending}
            >
              Request closure
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
