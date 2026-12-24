import { ArrowDown, ArrowRight, BookOpen, Cpu, Server, ShieldCheck } from "lucide-react";

const STEPS = [
  {
    label: "YOUR APPLICATION",
    sublabel: "Backend service sends customer request",
    icon: Server,
  },
  {
    label: "API REQUEST",
    sublabel: "Authenticated with X-API-Key",
    icon: ArrowRight,
  },
  {
    label: "RELAYAI API",
    sublabel: "Company-scoped intake & orchestration",
    icon: Cpu,
  },
  {
    label: "COMPANY KNOWLEDGE",
    sublabel: "Indexed documents & support context",
    icon: BookOpen,
  },
  {
    label: "GROUNDED RESPONSE",
    sublabel: "Structured ticket record & policy-checked output",
    icon: ShieldCheck,
  },
];

export function IntegrationDiagram() {
  return (
    <div className="rounded-xl border border-line bg-raised p-6 sm:p-8">
      <div className="mx-auto flex max-w-md flex-col items-center">
        {STEPS.map((step, idx) => {
          const Icon = step.icon;
          const isLast = idx === STEPS.length - 1;
          return (
            <div key={step.label} className="flex w-full flex-col items-center">
              <div className="flex w-full items-center gap-3.5 rounded-lg border border-line bg-page px-4 py-3">
                <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-md border border-line bg-raised text-brand">
                  <Icon className="h-4 w-4" aria-hidden="true" />
                </div>
                <div className="min-w-0">
                  <div className="font-mono text-xs font-semibold tracking-wider text-ink">
                    {step.label}
                  </div>
                  <div className="text-xs text-ink-muted">{step.sublabel}</div>
                </div>
              </div>

              {!isLast && (
                <div
                  aria-hidden="true"
                  className="relative my-1 flex h-7 w-6 items-center justify-center"
                >
                  <div className="h-full w-px bg-line" />
                  {idx === 1 && (
                    <span className="public-flow-indicator absolute top-0 h-2 w-2 rounded-full bg-brand" />
                  )}
                  <ArrowDown className="absolute -bottom-1 h-3 w-3 text-ink-muted" />
                </div>
              )}
            </div>
          );
        })}

        <div aria-hidden="true" className="relative my-1 flex h-7 w-6 items-center justify-center">
          <div className="h-full w-px bg-line" />
          <ArrowDown className="absolute -bottom-1 h-3 w-3 text-ink-muted" />
        </div>

        <div className="flex w-full items-center justify-between rounded-lg border border-brand/30 bg-brand/[0.04] px-4 py-3">
          <div>
            <div className="font-mono text-xs font-semibold tracking-wider text-ink">
              YOUR APPLICATION
            </div>
            <div className="text-xs text-ink-muted">
              Receives structured JSON response &amp; webhook events
            </div>
          </div>
          <span className="rounded-full border border-ok/30 bg-ok/10 px-2 py-0.5 font-mono text-[11px] font-medium text-ok">
            201 OK
          </span>
        </div>
      </div>
    </div>
  );
}
