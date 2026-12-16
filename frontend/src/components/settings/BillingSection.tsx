import { useState } from "react";
import { AlertTriangle, ExternalLink } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { useBilling, usePlanSettings } from "@/lib/queries";
import { api, getApiErrorMessage, type BillingInfo, type LimitKey } from "@/lib/api/client";

const STATUS_LABELS: Record<string, string> = {
  trialing: "Trial",
  active: "Active",
  past_due: "Payment failed",
  unpaid: "Unpaid",
  canceled: "Canceled",
  incomplete: "Awaiting first payment",
  incomplete_expired: "Expired",
  paused: "Paused",
};

const ENTITLEMENT_ROWS: { key: LimitKey; label: string }[] = [
  { key: "max_members", label: "Seats" },
  { key: "monthly_ticket_limit", label: "Tickets / month" },
  { key: "monthly_api_request_limit", label: "API requests / month" },
  { key: "monthly_ai_run_limit", label: "AI runs / month" },
  { key: "api_rate_limit", label: "API requests / minute" },
  { key: "max_knowledge_docs", label: "Knowledge documents" },
];

function day(value: string | null) {
  return value ? new Date(value.endsWith("Z") ? value : `${value}Z`).toLocaleDateString() : "—";
}

function show(value: number | null | undefined) {
  return value == null ? "unlimited" : value.toLocaleString();
}

/**
 * Settings → Billing (doc 19). Manual mode: the plan, its entitlements and how to contact
 * RelayAI. Stripe mode: subscription status, dates, a grace banner and, for the owner only,
 * Change plan (Stripe Checkout) and Manage billing (Stripe portal). The plan itself is never
 * changed here: RelayAI or Stripe decides it.
 */
export function BillingSection() {
  const { data: billing, isLoading } = useBilling();
  const { data: plan } = usePlanSettings();

  if (isLoading || !billing) {
    return <div className="px-5 py-3 text-sm text-muted-foreground">Loading billing…</div>;
  }
  return (
    <>
      {billing.grace_until && billing.subscription_status === "past_due" && (
        <div
          role="alert"
          className="flex items-start gap-2 px-5 py-3 text-xs bg-amber-500/10 text-amber-800 dark:text-amber-300"
        >
          <AlertTriangle className="h-4 w-4 shrink-0" />
          <span>
            The last payment failed. Your {billing.plan} plan stays active until{" "}
            {day(billing.grace_until)}; after that the workspace moves to the Starter plan.
            {billing.can_manage
              ? " Update the payment method in Manage billing."
              : " Ask the workspace owner to update the payment method."}
          </span>
        </div>
      )}
      <div className="px-5 py-3 text-sm grid grid-cols-2 gap-x-6 gap-y-1">
        <span className="text-muted-foreground">Plan</span>
        <span className="font-medium capitalize">{billing.plan}</span>
        {billing.billing_mode === "stripe" && billing.billing_source === "stripe" && (
          <>
            <span className="text-muted-foreground">Subscription</span>
            <span>
              {billing.subscription_status
                ? (STATUS_LABELS[billing.subscription_status] ?? billing.subscription_status)
                : "—"}
            </span>
            {billing.trial_end && billing.subscription_status === "trialing" && (
              <>
                <span className="text-muted-foreground">Trial ends</span>
                <span>{day(billing.trial_end)}</span>
              </>
            )}
            <span className="text-muted-foreground">Current period ends</span>
            <span>{day(billing.current_period_end)}</span>
          </>
        )}
      </div>
      {plan && (
        <div className="px-5 py-3">
          <div className="text-xs font-medium mb-1">Included in your plan</div>
          <div className="grid grid-cols-2 gap-x-6 gap-y-0.5 text-xs">
            {ENTITLEMENT_ROWS.map((row) => (
              <div key={row.key} className="contents">
                <span className="text-muted-foreground">{row.label}</span>
                <span className="font-mono">{show(plan.entitlements[row.key])}</span>
              </div>
            ))}
          </div>
        </div>
      )}
      {billing.billing_mode === "stripe" ? (
        <StripeActions billing={billing} />
      ) : (
        <ManualContact billing={billing} />
      )}
    </>
  );
}

function ManualContact({ billing }: { billing: BillingInfo }) {
  if (!billing.contact) return null;
  return (
    <div className="px-5 py-3 text-xs text-muted-foreground space-y-1">
      <p>{billing.contact.message}</p>
      <p className="flex flex-wrap gap-3">
        {billing.contact.email && (
          <a className="text-primary hover:underline" href={`mailto:${billing.contact.email}`}>
            {billing.contact.email}
          </a>
        )}
        <a className="text-primary hover:underline" href={billing.contact.url}>
          Contact RelayAI
        </a>
      </p>
    </div>
  );
}

function StripeActions({ billing }: { billing: BillingInfo }) {
  const [target, setTarget] = useState<string>("");
  const [busy, setBusy] = useState<"checkout" | "portal" | null>(null);
  // A live subscription changes plan in the Stripe portal; checkout starts a new one.
  const live =
    billing.billing_source === "stripe" &&
    ["trialing", "active", "past_due", "incomplete"].includes(billing.subscription_status ?? "");

  if (!billing.can_manage) {
    return (
      <div className="px-5 py-3 text-xs text-muted-foreground">
        Only the workspace owner can change the plan or manage billing.
      </div>
    );
  }

  async function open(kind: "checkout" | "portal") {
    setBusy(kind);
    try {
      const { url } =
        kind === "checkout" ? await api.billing.checkout(target) : await api.billing.portal();
      window.location.assign(url);
    } catch (err) {
      toast.error(getApiErrorMessage(err));
      setBusy(null);
    }
  }

  return (
    <div className="px-5 py-3 flex flex-wrap items-center gap-2">
      {!live && billing.purchasable_plans.length > 0 && (
        <>
          <Select value={target} onValueChange={setTarget}>
            <SelectTrigger className="h-8 w-40 text-xs" aria-label="Plan">
              <SelectValue placeholder="Choose a plan" />
            </SelectTrigger>
            <SelectContent>
              {billing.purchasable_plans.map((p) => (
                <SelectItem key={p} value={p} className="capitalize">
                  {p}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          <Button size="sm" disabled={!target || busy !== null} onClick={() => open("checkout")}>
            {busy === "checkout" ? "Opening…" : "Change plan"}
          </Button>
        </>
      )}
      {billing.stripe_customer_linked && (
        <Button size="sm" variant="outline" disabled={busy !== null} onClick={() => open("portal")}>
          <ExternalLink className="h-3.5 w-3.5 mr-1" />
          {busy === "portal"
            ? "Opening…"
            : live
              ? "Change plan or manage billing"
              : "Manage billing"}
        </Button>
      )}
    </div>
  );
}
