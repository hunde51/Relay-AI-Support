import { useEffect, useState } from "react";
import { Check, FileText, MessageSquare, UserRound } from "lucide-react";
import { cn } from "@/lib/utils";
import { usePrefersReducedMotion, useSeenOnce } from "./hooks";

/**
 * Human and AI collaboration: the team's approval queue. A proposal is approved
 * and sent once the panel is seen. Sample content.
 */

const QUEUE = [
  {
    id: "TKT-4F8A12",
    title: "Change billing email on sent invoice",
    type: "Reply",
    person: false,
    age: "2 min",
  },
  { id: "TKT-4F8A0C", title: "Export not working", type: "Question", person: false, age: "6 min" },
  {
    id: "TKT-4F89E7",
    title: "Charged twice, wants refund",
    type: "Hand-off",
    person: true,
    age: "11 min",
  },
];

export function ApprovalDemo() {
  const reduced = usePrefersReducedMotion();
  const [ref, seen] = useSeenOnce<HTMLDivElement>(0.5);
  const [approved, setApproved] = useState(false);

  useEffect(() => {
    if (reduced) {
      setApproved(true);
      return;
    }
    if (!seen) return;
    const t = window.setTimeout(() => setApproved(true), 1600);
    return () => window.clearTimeout(t);
  }, [seen, reduced]);

  return (
    <div
      ref={ref}
      className="overflow-hidden rounded-xl border border-rule bg-paper shadow-[0_24px_60px_-40px_rgba(16,21,18,0.35)]"
    >
      <div className="flex items-center justify-between border-b border-rule px-4 py-3">
        <span className="text-[14px] font-medium text-ink">Waiting for approval</span>
        <span className="rounded-full bg-[#F6E9E1] px-2 py-0.5 text-[12px] text-clay">
          {approved ? 2 : 3} open
        </span>
      </div>
      <div className="grid grid-cols-1 sm:grid-cols-[minmax(0,0.9fr)_minmax(0,1.3fr)]">
        <ul className="divide-y divide-rule border-b border-rule sm:border-b-0 sm:border-r">
          {QUEUE.map((q, i) => (
            <li key={q.id} className={cn("px-4 py-3", i === 0 && "bg-pale/50")}>
              <div className="mb-0.5 flex items-center justify-between gap-2 text-[12px] text-mute">
                <span className="font-geist-mono">{q.id}</span>
                <span>{q.age}</span>
              </div>
              <div className="truncate text-[14px] text-ink">{q.title}</div>
              <span
                className={cn(
                  "mt-1 inline-block rounded-full px-2 py-0.5 text-[11.5px]",
                  q.person ? "bg-[#F6E9E1] text-clay" : "bg-pale text-moss",
                  i === 0 && approved && "bg-moss text-ivory",
                )}
              >
                {i === 0 && approved ? "Sent" : q.type}
              </span>
            </li>
          ))}
        </ul>

        <div className="p-4">
          <div className="mb-3 rounded-lg bg-ivory px-3 py-2 text-[13.5px] text-ink">
            <div className="mb-0.5 flex items-center gap-1.5 text-[12px] text-mute">
              <MessageSquare className="h-3 w-3" aria-hidden="true" />
              Customer
            </div>
            Can I change the billing email on an invoice that&apos;s already been sent?
          </div>
          <div
            className={cn(
              "rounded-lg border p-3 transition-colors duration-200",
              approved ? "border-moss/40 bg-pale/40" : "border-clay/40",
            )}
          >
            <div className="mb-1 text-[12px] text-moss">Draft reply · from 2 sources</div>
            <p className="text-[13.5px] leading-relaxed text-ink">
              Yes. Open Settings → Billing, update the email, then choose Resend invoice. The new
              address is used for future invoices too.
            </p>
            <div className="mt-2 flex flex-wrap gap-1.5">
              {["billing-policy.pdf · p. 4", "invoices-faq.md"].map((s) => (
                <span
                  key={s}
                  className="inline-flex items-center gap-1 rounded border border-rule px-1.5 py-0.5 text-[11.5px] text-mute"
                >
                  <FileText className="h-3 w-3" aria-hidden="true" />
                  {s}
                </span>
              ))}
            </div>
          </div>
          <div
            className="mt-3 flex min-h-9 flex-wrap items-center gap-2 text-[13px]"
            aria-live="polite"
          >
            {approved ? (
              <span className="inline-flex items-center gap-1.5 text-moss">
                <Check className="h-4 w-4" aria-hidden="true" />
                Approved by Maya · sent to the customer
              </span>
            ) : (
              <>
                <span className="rounded-md bg-moss px-3 py-1.5 font-medium text-ivory">
                  Approve and send
                </span>
                <span className="rounded-md border border-rule px-3 py-1.5 text-ink">Edit</span>
                <span className="rounded-md border border-rule px-3 py-1.5 text-ink">Reject</span>
                <span className="ml-auto inline-flex items-center gap-1 text-[12px] text-clay">
                  <UserRound className="h-3.5 w-3.5" aria-hidden="true" />
                  Needs a person
                </span>
              </>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
