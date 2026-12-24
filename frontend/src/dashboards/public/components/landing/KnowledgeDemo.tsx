import { useEffect, useState } from "react";
import { Check, FileText, Loader2, Search } from "lucide-react";
import { cn } from "@/lib/utils";
import { usePrefersReducedMotion, useSeenOnce } from "./hooks";

/**
 * Knowledge and RAG: a document goes from uploaded to searchable, then a question
 * finds the passages an answer is built from. Statuses match the product's ingestion states.
 * Sample content.
 */

const DOCS = [
  { name: "billing-policy.pdf", meta: "12 pages · version 3" },
  { name: "invoices-faq.md", meta: "48 sections · version 1" },
  { name: "account-settings.docx", meta: "7 pages · version 2", processing: true },
];

const RESULTS = [
  {
    doc: "billing-policy.pdf",
    where: "page 4",
    score: 0.86,
    text: "The billing email can be changed at any time under Settings → Billing. Sent invoices can be re-sent to the new address.",
  },
  {
    doc: "invoices-faq.md",
    where: "Resending invoices",
    score: 0.79,
    text: "Choose Resend invoice on any invoice to deliver it again. Earlier copies are not changed.",
  },
  {
    doc: "account-settings.docx",
    where: "page 2",
    score: 0.66,
    text: "Only admins can edit billing details for an organization.",
  },
];

export function KnowledgeDemo() {
  const reduced = usePrefersReducedMotion();
  const [ref, seen] = useSeenOnce<HTMLDivElement>(0.4);
  const [stage, setStage] = useState(0); // 0 processing · 1 ready · 2 results

  useEffect(() => {
    if (reduced) {
      setStage(2);
      return;
    }
    if (!seen) return;
    const a = window.setTimeout(() => setStage(1), 1100);
    const b = window.setTimeout(() => setStage(2), 1900);
    return () => {
      window.clearTimeout(a);
      window.clearTimeout(b);
    };
  }, [seen, reduced]);

  return (
    <div
      ref={ref}
      className="overflow-hidden rounded-xl border border-line bg-raised shadow-[0_24px_60px_-40px_rgb(0_0_0/0.35)]"
    >
      <div className="flex items-center justify-between border-b border-line px-4 py-3">
        <span className="text-[14px] font-medium text-ink">Knowledge</span>
        <span className="text-[12px] text-ink-muted">Acme Inc · production</span>
      </div>

      <ul className="divide-y divide-line">
        {DOCS.map((d) => {
          const ready = !d.processing || stage >= 1;
          return (
            <li key={d.name} className="flex items-center gap-3 px-4 py-2.5">
              <FileText className="h-4 w-4 flex-none text-ink-muted" aria-hidden="true" />
              <span className="min-w-0 flex-1">
                <span className="block truncate text-[14px] text-ink">{d.name}</span>
                <span className="block text-[12px] text-ink-muted">{d.meta}</span>
              </span>
              <span
                className={cn(
                  "inline-flex flex-none items-center gap-1 rounded-full px-2 py-0.5 text-[12px] transition-colors duration-200",
                  ready ? "bg-brand-soft text-brand" : "bg-page-alt text-ink-muted",
                )}
              >
                {ready ? (
                  <Check className="h-3 w-3" aria-hidden="true" />
                ) : (
                  <Loader2
                    className="h-3 w-3 animate-spin motion-reduce:animate-none"
                    aria-hidden="true"
                  />
                )}
                {ready ? "Ready" : "Processing"}
              </span>
            </li>
          );
        })}
      </ul>

      <div className="border-t border-line bg-page-alt p-4">
        <div className="mb-3 flex items-center gap-2 rounded-lg border border-line bg-raised px-3 py-2 text-[14px] text-ink">
          <Search className="h-4 w-4 flex-none text-ink-muted" aria-hidden="true" />
          <span className="truncate">change billing email after invoice was sent</span>
        </div>
        <ul className="space-y-2">
          {RESULTS.map((r, i) => (
            <li
              key={r.doc}
              className={cn(
                "rounded-lg border border-line bg-raised p-3 transition-all duration-300",
                stage >= 2 ? "translate-y-0 opacity-100" : "translate-y-2 opacity-0",
              )}
              style={{ transitionDelay: reduced ? "0ms" : `${i * 60}ms` }}
            >
              <div className="mb-1 flex items-center justify-between gap-3 text-[12px]">
                <span className="truncate text-brand">
                  {r.doc} · {r.where}
                </span>
                <span className="flex flex-none items-center gap-2 text-ink-muted">
                  <span className="hidden h-1 w-14 overflow-hidden rounded-full bg-line xs:block">
                    <span
                      className="block h-full rounded-full bg-brand"
                      style={{ width: `${Math.round(r.score * 100)}%` }}
                    />
                  </span>
                  {r.score.toFixed(2)}
                </span>
              </div>
              <p className="text-[13.5px] leading-snug text-ink">{r.text}</p>
            </li>
          ))}
        </ul>
      </div>
    </div>
  );
}
