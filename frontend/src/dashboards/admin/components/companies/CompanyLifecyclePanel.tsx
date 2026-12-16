/**
 * Company lifecycle controls (doc 20): suspend / restore with a customer-facing message, closure
 * (closing for 30 days → final closure), legal hold, and recovery actions with an evidence
 * reference. Each control is shown only to roles that hold its permission; sensitive actions
 * ask for re-authentication through the shared dialog.
 */
import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { Checkbox } from "@/components/ui/checkbox";
import {
  PERM,
  adminApi,
  can,
  getAdminErrorMessage,
  type AdminCompanyDetail,
} from "@/lib/api/adminClient";
import { usePlatformMe } from "../../hooks/usePlatformMe";
import { ReasonDialog } from "../ReasonDialog";

type Action =
  | "suspend"
  | "restore"
  | "schedule"
  | "cancelClosure"
  | "finalize"
  | "holdOn"
  | "holdOff"
  | "owner"
  | "recover";

const DEFAULT_MESSAGE = "This account has been suspended. Contact RelayAI support for assistance.";

export function CompanyLifecyclePanel({ company }: { company: AdminCompanyDetail }) {
  const qc = useQueryClient();
  const { data: me } = usePlatformMe();
  const [action, setAction] = useState<Action | null>(null);
  const [message, setMessage] = useState(DEFAULT_MESSAGE);
  const [userId, setUserId] = useState("");
  const [evidence, setEvidence] = useState("");
  const [force, setForce] = useState(false);

  function open(a: Action) {
    setAction(a);
    setMessage(company.suspended_customer_message || DEFAULT_MESSAGE);
    setUserId("");
    setEvidence("");
    setForce(false);
  }

  async function run(reason: string) {
    const id = company.id;
    try {
      switch (action) {
        case "suspend":
          await adminApi.suspend(id, reason, message.trim());
          toast.success("Company suspended; owner and admins notified");
          break;
        case "restore":
          await adminApi.restore(id, reason);
          toast.success("Company restored");
          break;
        case "schedule":
          await adminApi.scheduleClosure(id, reason, message.trim());
          toast.success("Closure scheduled in 30 days; owner notified");
          break;
        case "cancelClosure":
          await adminApi.cancelClosure(id, reason);
          toast.success("Closure canceled (company stays suspended)");
          break;
        case "finalize":
          await adminApi.finalizeClosureNow(id, reason);
          toast.success("Final closure requested — see Approvals");
          break;
        case "holdOn":
        case "holdOff":
          await adminApi.setLegalHold(id, action === "holdOn", reason);
          toast.success(action === "holdOn" ? "Legal hold set" : "Legal hold released");
          break;
        case "owner": {
          const res = await adminApi.setOwner(id, userId.trim(), reason, evidence.trim(), force);
          toast.success(
            "approval" in res ? "Forced reassignment sent for approval" : "Owner reassigned",
          );
          break;
        }
        case "recover":
          await adminApi.recoverAdmin(id, userId.trim(), reason, evidence.trim());
          toast.success("Admin recovered");
          break;
      }
      setAction(null);
      qc.invalidateQueries({ queryKey: ["platform", "companies", id] });
      qc.invalidateQueries({ queryKey: ["platform", "audit", id] });
      qc.invalidateQueries({ queryKey: ["platform", "approvals"] });
    } catch (err) {
      toast.error(getAdminErrorMessage(err));
    }
  }

  const status = company.status;
  const recovery = action === "owner" || action === "recover";
  const needsMessage = action === "suspend" || action === "schedule";
  const titles: Record<Action, string> = {
    suspend: `Suspend ${company.name}`,
    restore: `Restore ${company.name}`,
    schedule: "Schedule closure (30 days)",
    cancelClosure: "Cancel closure",
    finalize: "Close now (needs approval)",
    holdOn: "Set legal hold",
    holdOff: "Release legal hold",
    owner: "Reassign owner",
    recover: "Recover an admin",
  };
  const descriptions: Partial<Record<Action, string>> = {
    suspend:
      "Blocks portal sign-in (the owner keeps a status/export view), API keys, widget, AI, webhooks and outbound email. Inbound email is held. Data and keys are kept.",
    schedule:
      "The company becomes closing: access stays blocked and the owner can export data until the final closure date.",
    finalize:
      "Final closure deletes tickets, customers, knowledge and members (usage, billing and audit are kept). Another superadmin must approve.",
    owner:
      "Only when the current owner is not an active admin, unless forced (approval). Everyone affected is emailed — never the internal reason.",
    recover: "Only when the company has no active admin, or to restore the current owner.",
  };

  const controls = [
    can(me, PERM.suspend) && status === "active" && (
      <Button key="s" size="sm" variant="destructive" onClick={() => open("suspend")}>
        Suspend
      </Button>
    ),
    can(me, PERM.suspend) && status === "suspended" && (
      <Button key="r" size="sm" variant="outline" onClick={() => open("restore")}>
        Restore
      </Button>
    ),
    can(me, PERM.closure) && (status === "active" || status === "suspended") && (
      <Button key="c" size="sm" variant="outline" onClick={() => open("schedule")}>
        Schedule closure
      </Button>
    ),
    can(me, PERM.closure) && status === "closing" && (
      <Button key="cc" size="sm" variant="outline" onClick={() => open("cancelClosure")}>
        Cancel closure
      </Button>
    ),
    can(me, PERM.closure) && status === "closing" && !company.legal_hold && (
      <Button key="f" size="sm" variant="destructive" onClick={() => open("finalize")}>
        Close now…
      </Button>
    ),
    can(me, PERM.legalHold) && status !== "closed" && (
      <Button
        key="h"
        size="sm"
        variant="outline"
        onClick={() => open(company.legal_hold ? "holdOff" : "holdOn")}
      >
        {company.legal_hold ? "Release legal hold" : "Legal hold"}
      </Button>
    ),
    can(me, PERM.recovery) && status !== "closed" && (
      <Button key="o" size="sm" variant="ghost" onClick={() => open("owner")}>
        Reassign owner
      </Button>
    ),
    can(me, PERM.recovery) && status !== "closed" && (
      <Button key="ra" size="sm" variant="ghost" onClick={() => open("recover")}>
        Recover admin
      </Button>
    ),
  ].filter(Boolean);

  return (
    <div className="space-y-3">
      {(status === "suspended" || status === "closing") && (
        <div className="rounded-md bg-destructive/5 border border-destructive/20 px-3 py-2 text-xs space-y-1">
          {company.suspended_reason && (
            <div className="text-destructive">
              <strong>Internal reason:</strong> {company.suspended_reason}
            </div>
          )}
          {company.suspended_customer_message && (
            <div>
              <strong>Shown to the company:</strong> {company.suspended_customer_message}
            </div>
          )}
          {company.closure_scheduled_for && (
            <div>
              <strong>Final closure:</strong>{" "}
              {new Date(company.closure_scheduled_for).toLocaleString()}
            </div>
          )}
        </div>
      )}
      {status === "closed" && company.closed_at && (
        <div className="rounded-md bg-muted px-3 py-2 text-xs">
          Closed on {new Date(company.closed_at).toLocaleString()}. Usage, billing and audit records
          are kept.
        </div>
      )}
      {company.legal_hold && (
        <div className="rounded-md border border-amber-300 bg-amber-50 px-3 py-2 text-xs text-amber-900">
          Legal hold: final closure, closure purges and audit retention are paused for this company.
        </div>
      )}
      {controls.length > 0 && <div className="flex flex-wrap gap-2">{controls}</div>}

      <ReasonDialog
        open={action !== null}
        title={action ? titles[action] : ""}
        description={action ? descriptions[action] : undefined}
        confirmLabel={action ? titles[action] : "Confirm"}
        minLength={recovery ? 20 : 10}
        destructive={action === "suspend" || action === "finalize" || action === "schedule"}
        extraValid={
          (!needsMessage || message.trim().length >= 10) &&
          (!recovery || (userId.trim().length > 0 && evidence.trim().length > 0))
        }
        onConfirm={run}
        onClose={() => setAction(null)}
      >
        {needsMessage && (
          <div className="space-y-1.5">
            <Label>Message to the company (emailed and shown on sign-in)</Label>
            <Textarea value={message} onChange={(e) => setMessage(e.target.value)} rows={3} />
          </div>
        )}
        {recovery && (
          <>
            <div className="space-y-1.5">
              <Label>User id</Label>
              <Input
                value={userId}
                onChange={(e) => setUserId(e.target.value)}
                placeholder="USR-…"
              />
              <p className="text-xs text-muted-foreground">
                Admins: {company.admins.map((a) => `${a.name} (${a.id})`).join(", ") || "none"}
              </p>
            </div>
            <div className="space-y-1.5">
              <Label>Evidence reference (ticket, contract…)</Label>
              <Input
                value={evidence}
                maxLength={200}
                onChange={(e) => setEvidence(e.target.value)}
              />
            </div>
            {action === "owner" && (
              <label className="flex items-center gap-2 text-xs">
                <Checkbox checked={force} onCheckedChange={(v) => setForce(v === true)} />
                Force even though the current owner is an active admin (approval required; the owner
                is emailed immediately)
              </label>
            )}
          </>
        )}
      </ReasonDialog>
    </div>
  );
}
