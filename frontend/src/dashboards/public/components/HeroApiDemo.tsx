import { useEffect, useState } from "react";
import { CodeBlock } from "./CodeBlock";

const HERO_REQUEST_CODE = `import httpx

resp = httpx.post(
    "https://api.relayai.io/v1/tickets",
    headers={"X-API-Key": "relay_live_9a4f..."},
    json={
        "title": "Invoice PDF missing VAT ID",
        "message": "How do I update billing details?",
        "priority": "medium",
        "category": "billing",
    },
)`;

const HERO_RESPONSE_JSON = `{
  "id": "TKT-4F8A12",
  "status": "open",
  "priority": "medium",
  "category": "billing",
  "source": "api",
  "organization_id": "ORG-9C1B2D04E8A1"
}`;

type DemoPhase = 0 | 1 | 2 | 3;

export function HeroApiDemo() {
  const [phase, setPhase] = useState<DemoPhase>(3);

  useEffect(() => {
    const prefersReduced =
      typeof window !== "undefined" &&
      window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    if (prefersReduced) {
      setPhase(3);
      return;
    }

    let cancelled = false;
    const timers: number[] = [];

    const runCycle = () => {
      if (cancelled) return;
      setPhase(0);
      timers.push(window.setTimeout(() => !cancelled && setPhase(1), 650));
      timers.push(window.setTimeout(() => !cancelled && setPhase(2), 1400));
      timers.push(window.setTimeout(() => !cancelled && setPhase(3), 2100));
      timers.push(window.setTimeout(runCycle, 6500));
    };

    runCycle();
    return () => {
      cancelled = true;
      timers.forEach((t) => window.clearTimeout(t));
    };
  }, []);

  return (
    <div className="space-y-3">
      <CodeBlock
        title="backend_client.py — Supported POST /v1/tickets"
        language="python"
        code={HERO_REQUEST_CODE}
      />

      <div className="rounded-lg border border-[#E6E3DD] bg-white p-4 shadow-xs">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[#E6E3DD] pb-3">
          <div className="flex items-center gap-2 text-xs font-mono">
            <span className="rounded bg-[#EFECE5] px-2 py-0.5 font-medium text-[#191919]">
              POST
            </span>
            <span className="text-[#191919]">/v1/tickets</span>
          </div>

          <div className="flex items-center gap-2">
            <span
              className={`h-2 w-2 rounded-full transition-colors duration-300 ${
                phase >= 1 ? "bg-[#9C3D32]" : "bg-[#D8D4CC]"
              }`}
              aria-hidden="true"
            />
            <span
              className={`inline-flex items-center rounded-full border px-2.5 py-0.5 font-mono text-[11px] font-medium transition-opacity duration-300 ${
                phase >= 3
                  ? "opacity-100 border-[#23865B]/30 bg-[#23865B]/10 text-[#23865B]"
                  : "opacity-50 border-[#E6E3DD] bg-[#F7F6F2] text-[#696969]"
              }`}
            >
              {phase >= 3 ? "201 CREATED" : phase >= 1 ? "ROUTING..." : "READY"}
            </span>
          </div>
        </div>

        <div className="mt-3">
          <div className="mb-1.5 flex items-center justify-between text-[11px] font-medium uppercase tracking-wider text-[#696969]">
            <span>Response</span>
            <span className="font-mono normal-case text-[#696969]">TicketResponse</span>
          </div>
          <pre
            className={`overflow-x-auto rounded-md bg-[#171717] p-3 font-mono text-xs leading-relaxed text-[#EAE7E0] transition-opacity duration-300 ${
              phase >= 2 ? "opacity-100" : "opacity-40"
            }`}
          >
            <code>{HERO_RESPONSE_JSON}</code>
          </pre>
        </div>
      </div>
    </div>
  );
}
