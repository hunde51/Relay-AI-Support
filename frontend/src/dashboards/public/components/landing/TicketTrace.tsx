import { useEffect, useRef, useState } from "react";
import { FileText, Pause, Play, RotateCcw, UserRound } from "lucide-react";
import { cn } from "@/lib/utils";
import { usePrefersReducedMotion, useInView } from "./hooks";

/**
 * Hero demonstration: one support ticket traced through RelayAI's workflow.
 * Steps mirror the real LangGraph nodes (backend/app/ai_engine/workflow/graph.py).
 * Green marks the AI's work, clay marks the moment a person is involved.
 * All content is illustrative sample data.
 */

type Step = { label: string; detail?: string; node: string; human?: boolean };

type Scenario = {
  id: string;
  tab: string;
  channel: string;
  customer: string;
  steps: Step[];
  sources: string[];
  result:
    | { kind: "draft"; heading: string; text: string }
    | { kind: "handoff"; heading: string; text: string };
};

const SCENARIOS: Scenario[] = [
  {
    id: "answer",
    tab: "Answered from your docs",
    channel: "Customer · in your app",
    customer: "Can I change the billing email on an invoice that's already been sent?",
    steps: [
      { label: "Ticket received", detail: "POST /v1/tickets", node: "load_context" },
      {
        label: "Understood the question",
        detail: "billing · calm · one ask",
        node: "analyze_ticket",
      },
      { label: "Searched your documents", detail: "3 passages found", node: "retrieve_evidence" },
      { label: "Chose to reply", node: "apply_policy" },
      {
        label: "Drafted and checked the reply",
        detail: "sources · language · no secrets",
        node: "validate_proposal",
      },
      { label: "Waiting for your team", node: "decide_approval", human: true },
    ],
    sources: ["billing-policy.pdf · p. 4", "invoices-faq.md"],
    result: {
      kind: "draft",
      heading: "Reply ready for approval",
      text: "Yes. Open Settings → Billing, update the email, then choose Resend invoice. The new address is used for future invoices too.",
    },
  },
  {
    id: "question",
    tab: "Asks a question",
    channel: "Customer · website widget",
    customer: "My export isn't working.",
    steps: [
      { label: "Ticket received", detail: "widget", node: "load_context" },
      {
        label: "Understood the question",
        detail: "technical · details missing",
        node: "analyze_ticket",
      },
      {
        label: "Searched your documents",
        detail: "2 passages, not enough",
        node: "retrieve_evidence",
      },
      { label: "Chose to ask the customer", node: "apply_policy" },
      { label: "Drafted and checked the question", node: "validate_proposal" },
      { label: "Waiting for your team", node: "decide_approval", human: true },
    ],
    sources: ["exports.md", "reports-guide.pdf · p. 2"],
    result: {
      kind: "draft",
      heading: "Question ready for approval",
      text: "Sorry about that. Which export are you using, invoices as PDF or the reports CSV? And roughly when did it last work?",
    },
  },
  {
    id: "handoff",
    tab: "Hands over to a person",
    channel: "Customer · email",
    customer:
      "Third time I've been charged twice. Refund me today or I'm disputing it with my bank.",
    steps: [
      { label: "Ticket received", detail: "email", node: "load_context" },
      {
        label: "Understood the question",
        detail: "billing · angry · refund",
        node: "analyze_ticket",
      },
      {
        label: "Searched your documents",
        detail: "refund policy found",
        node: "retrieve_evidence",
      },
      {
        label: "Chose a person, not a reply",
        detail: "refund + upset customer",
        node: "apply_policy",
      },
      { label: "Wrote a note for your team", node: "downgrade_to_handoff" },
      { label: "Waiting for your team", node: "decide_approval", human: true },
    ],
    sources: ["refund-policy.md · §2"],
    result: {
      kind: "handoff",
      heading: "Note for your team · no AI reply sent",
      text: "Customer reports a third duplicate charge and mentions a bank dispute. Check this account's charges for the last 60 days before replying. Refund rules: refund-policy.md §2.",
    },
  },
];

const STEP_MS = 950;
const HOLD_MS = 4200;

export function TicketTrace() {
  const reduced = usePrefersReducedMotion();
  const [rootRef, inView] = useInView<HTMLDivElement>(0.3);
  const [scenarioIndex, setScenarioIndex] = useState(0);
  const [phase, setPhase] = useState(0); // 0..steps.length → steps; steps.length+1 → result shown
  const [paused, setPaused] = useState(false);
  const [technical, setTechnical] = useState(false);
  const userPicked = useRef(false);

  const scenario = SCENARIOS[scenarioIndex];
  const total = scenario.steps.length + 1;
  const done = phase >= total;
  const running = !reduced && inView && !paused;

  // Reduced motion: show the finished state straight away.
  useEffect(() => {
    if (reduced) setPhase(total);
  }, [reduced, total]);

  useEffect(() => {
    if (!running) return;
    if (phase < total) {
      const t = window.setTimeout(() => setPhase((p) => p + 1), phase === 0 ? 500 : STEP_MS);
      return () => window.clearTimeout(t);
    }
    // Finished: hold, then move on (to the next scenario unless the visitor picked one).
    const t = window.setTimeout(() => {
      if (!userPicked.current) setScenarioIndex((i) => (i + 1) % SCENARIOS.length);
      setPhase(0);
    }, HOLD_MS);
    return () => window.clearTimeout(t);
  }, [running, phase, total]);

  const pick = (i: number) => {
    userPicked.current = true;
    setScenarioIndex(i);
    setPhase(reduced ? SCENARIOS[i].steps.length + 1 : 0);
  };

  const sourcesVisible = phase >= 3;
  const isHandoff = scenario.result.kind === "handoff";

  return (
    <div ref={rootRef} className="relative">
      <div
        role="tablist"
        aria-label="Example tickets"
        className="mb-3 flex gap-1 overflow-x-auto rounded-lg border border-night-rule bg-forest-2/80 p-1 [scrollbar-width:none]"
      >
        {SCENARIOS.map((s, i) => (
          <button
            key={s.id}
            type="button"
            role="tab"
            aria-selected={i === scenarioIndex}
            onClick={() => pick(i)}
            className={cn(
              "min-h-9 flex-none rounded-md px-3 text-[13px] transition-colors duration-200 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sage",
              i === scenarioIndex ? "bg-charcoal text-ivory" : "text-night-mute hover:text-ivory",
            )}
          >
            {s.tab}
          </button>
        ))}
      </div>

      <div className="rounded-xl border border-night-rule bg-forest-2 p-4 shadow-[0_30px_80px_-40px_rgba(0,0,0,0.8)] sm:p-5">
        {/* Customer message */}
        <div
          key={scenario.id + "-msg"}
          className="landing-enter mb-4 max-w-[92%] rounded-xl rounded-bl-sm bg-ivory px-3.5 py-2.5 text-ink"
        >
          <div className="mb-0.5 text-[12px] text-mute">{scenario.channel}</div>
          <p className="text-[14px] leading-snug">{scenario.customer}</p>
        </div>

        {/* Workflow steps */}
        <ol className="relative mb-3 space-y-0.5" aria-label="What RelayAI does with this ticket">
          <span
            aria-hidden="true"
            className="absolute bottom-3 left-[7px] top-3 w-px bg-night-rule"
          />
          {scenario.steps.map((step, i) => {
            const state = phase > i + 1 ? "done" : phase === i + 1 ? "active" : "waiting";
            const human = step.human;
            return (
              <li
                key={scenario.id + i}
                className="relative flex flex-wrap items-baseline gap-x-3 py-1 pl-6 text-[14px]"
              >
                <span
                  aria-hidden="true"
                  className={cn(
                    "landing-step-dot absolute left-0.5 top-[9px] h-[11px] w-[11px] rounded-full border",
                    state === "waiting" && "border-[#3A443D] bg-forest-2",
                    state === "done" &&
                      (human ? "border-clay bg-clay" : "border-[#3E5A43] bg-[#3E5A43]"),
                    state === "active" &&
                      (human
                        ? "border-clay-soft bg-clay-soft shadow-[0_0_0_4px_rgba(229,154,114,0.18)]"
                        : "border-sage bg-sage shadow-[0_0_0_4px_rgba(184,216,176,0.18)]"),
                  )}
                />
                <span
                  className={cn(
                    "transition-colors duration-300",
                    state === "waiting"
                      ? "text-[#6F7871]"
                      : state === "active"
                        ? "text-ivory"
                        : "text-[#C9CEC6]",
                  )}
                >
                  {step.label}
                </span>
                {(technical || step.detail) && (
                  <span
                    className={cn(
                      "font-geist-mono text-[12px] transition-colors duration-300",
                      state === "waiting" ? "text-[#4F5852]" : "text-night-mute",
                    )}
                  >
                    {technical ? step.node : step.detail}
                  </span>
                )}
              </li>
            );
          })}
        </ol>

        {/* Sources found */}
        <div
          className={cn(
            "mb-3 ml-6 flex flex-wrap gap-1.5 transition-opacity duration-300",
            sourcesVisible ? "opacity-100" : "opacity-0",
          )}
        >
          {scenario.sources.map((s) => (
            <span
              key={s}
              className="inline-flex items-center gap-1 rounded-md border border-night-rule px-2 py-0.5 text-[12px] text-night-mute"
            >
              <FileText className="h-3 w-3" aria-hidden="true" />
              {s}
            </span>
          ))}
        </div>

        {/* Result */}
        <div
          className={cn(
            "rounded-lg border p-3.5 transition-all duration-300",
            isHandoff ? "border-[#4A3326] bg-[#1F1814]" : "border-[#3A2E26] bg-[#1C1714]",
            done ? "translate-y-0 opacity-100" : "translate-y-1 opacity-30",
          )}
          aria-live="polite"
        >
          <div className="mb-1.5 flex items-center gap-1.5 text-[12px] text-clay-soft">
            <UserRound className="h-3.5 w-3.5" aria-hidden="true" />
            {done ? scenario.result.heading : "Preparing…"}
          </div>
          <p className="mb-3 text-[14px] leading-relaxed text-[#E6E2DA]">
            {isHandoff ? scenario.result.text : `“${scenario.result.text}”`}
          </p>
          <div className="flex flex-wrap items-center gap-2 text-[13px]">
            {isHandoff ? (
              <>
                <span className="rounded-md bg-clay-soft px-2.5 py-1 font-medium text-forest">
                  Approve hand-off
                </span>
                <span className="rounded-md border border-[#3A443D] px-2.5 py-1 text-[#C9CEC6]">
                  Edit note
                </span>
              </>
            ) : (
              <>
                <span className="rounded-md bg-sage px-2.5 py-1 font-medium text-forest">
                  Approve and send
                </span>
                <span className="rounded-md border border-[#3A443D] px-2.5 py-1 text-[#C9CEC6]">
                  Edit
                </span>
                <span className="rounded-md border border-[#3A443D] px-2.5 py-1 text-[#C9CEC6]">
                  Reject
                </span>
              </>
            )}
          </div>
        </div>

        {/* Footer: event + controls */}
        <div className="mt-3 flex flex-wrap items-center justify-between gap-2">
          <span className="font-geist-mono text-[12px] text-[#6F7871]">
            webhook → ai.proposal.created
          </span>
          <div className="flex items-center gap-1.5">
            <button
              type="button"
              onClick={() => setTechnical((v) => !v)}
              aria-pressed={technical}
              className="min-h-9 rounded-md border border-night-rule px-2.5 text-[12px] text-night-mute transition-colors hover:text-ivory focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sage"
            >
              {technical ? "Plain steps" : "Show workflow nodes"}
            </button>
            {!reduced && (
              <button
                type="button"
                onClick={() =>
                  done && paused ? (setPhase(0), setPaused(false)) : setPaused((v) => !v)
                }
                aria-label={paused ? "Play demonstration" : "Pause demonstration"}
                className="inline-flex h-9 w-9 items-center justify-center rounded-md border border-night-rule text-night-mute transition-colors hover:text-ivory focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sage"
              >
                {paused ? (
                  done ? (
                    <RotateCcw className="h-3.5 w-3.5" />
                  ) : (
                    <Play className="h-3.5 w-3.5" />
                  )
                ) : (
                  <Pause className="h-3.5 w-3.5" />
                )}
              </button>
            )}
          </div>
        </div>
      </div>
      <p className="mt-2 text-[12px] text-[#6F7871]">
        Example tickets. Every AI reply waits for your team&apos;s approval.
      </p>
    </div>
  );
}
