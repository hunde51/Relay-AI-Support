import { useEffect, useRef, useState } from "react";
import { cn } from "@/lib/utils";
import { usePrefersReducedMotion } from "./hooks";

/**
 * "AI agent capabilities": the real workflow (backend/app/ai_engine/workflow/graph.py),
 * explained one step at a time. On wide screens the diagram stays in view and the step
 * being read is highlighted; on small screens the steps simply stack.
 */

type Kind = "data" | "rule" | "ai" | "person";

const STEPS: { title: string; text: string; detail: string; nodes: string; kind: Kind }[] = [
  {
    title: "Read the ticket",
    text: "The conversation so far, who the customer is, and your organization's rules.",
    detail: "Only this organization's data is loaded.",
    nodes: "load_context",
    kind: "data",
  },
  {
    title: "Check it may help",
    text: "Is the ticket open, is AI turned on for this channel, is there quota left? If not, it stops here.",
    detail: "Widget on by default · email and API when you switch them on",
    nodes: "check_eligibility",
    kind: "rule",
  },
  {
    title: "Understand and search, at the same time",
    text: "The model works out the topic, mood, urgency and what is being asked, while your knowledge base is searched for passages that answer it.",
    detail: "Two steps in parallel · a failure in either is recorded, never hidden",
    nodes: "analyze_ticket ∥ retrieve_evidence",
    kind: "ai",
  },
  {
    title: "Choose what to do",
    text: "Reply, ask a question, escalate, leave an internal note, or do nothing. Fixed rules decide, not the model, so angry, sensitive or suspicious tickets never get an automatic answer.",
    detail: "Your AI settings apply here",
    nodes: "apply_policy",
    kind: "rule",
  },
  {
    title: "Write the draft and check it",
    text: "The draft must cite your documents, fit the length, match the customer's language and contain no secrets. A fixable draft gets one repair attempt.",
    detail: "Unsupported claims are not let through",
    nodes: "generate_proposal → validate_proposal → repair_proposal",
    kind: "ai",
  },
  {
    title: "Hand over when it should",
    text: "If the draft fails its checks or the ticket needs judgement, your team gets a ready note with the facts and sources, and no AI text goes to the customer.",
    detail: "A person always sees why",
    nodes: "downgrade_to_handoff",
    kind: "person",
  },
  {
    title: "Ask your team",
    text: "The proposal waits in your team's queue. Approve, edit or reject; only then does anything reach the customer.",
    detail: "Your app is told through a webhook",
    nodes: "decide_approval → build_outcome",
    kind: "person",
  },
];

const KIND_LABEL: Record<Kind, string> = {
  data: "Reads your data",
  rule: "Fixed rules",
  ai: "Uses AI",
  person: "Your team",
};

export function WorkflowSection() {
  const reduced = usePrefersReducedMotion();
  const [active, setActive] = useState(0);
  const refs = useRef<(HTMLLIElement | null)[]>([]);

  useEffect(() => {
    if (typeof IntersectionObserver === "undefined") return;
    const observer = new IntersectionObserver(
      (entries) => {
        for (const entry of entries) {
          if (entry.isIntersecting) setActive(Number((entry.target as HTMLElement).dataset.index));
        }
      },
      { rootMargin: "-45% 0px -50% 0px" },
    );
    refs.current.forEach((el) => el && observer.observe(el));
    return () => observer.disconnect();
  }, []);

  return (
    <div className="grid grid-cols-1 gap-10 lg:grid-cols-12 lg:gap-16">
      {/* Diagram: sticky on wide screens */}
      <div className="hidden lg:col-span-5 lg:block">
        <div className="sticky top-28">
          <ol className="relative space-y-1.5" aria-hidden="true">
            <span className="absolute bottom-5 left-[15px] top-5 w-px bg-line" />
            {STEPS.map((step, i) => {
              const on = i === active;
              const past = i < active;
              const person = step.kind === "person";
              return (
                <li
                  key={step.title}
                  className={cn(
                    "relative flex items-center gap-4 rounded-lg py-2.5 pl-1 pr-3 transition-colors",
                    reduced ? "" : "duration-200",
                    on && (person ? "bg-human-soft" : "bg-brand-soft"),
                  )}
                >
                  <span
                    className={cn(
                      "landing-step-dot relative z-10 flex h-[22px] w-[22px] flex-none items-center justify-center rounded-full border-2 bg-page",
                      on
                        ? person
                          ? "border-human"
                          : "border-brand"
                        : past
                          ? "border-brand-muted"
                          : "border-line",
                    )}
                  >
                    <span
                      className={cn(
                        "h-2 w-2 rounded-full",
                        on
                          ? person
                            ? "bg-human"
                            : "bg-brand"
                          : past
                            ? "bg-brand-muted"
                            : "bg-transparent",
                      )}
                    />
                  </span>
                  <span className="min-w-0 flex-1">
                    <span
                      className={cn(
                        "block text-[15px] font-medium",
                        on ? "text-ink" : "text-ink-muted",
                      )}
                    >
                      {step.title}
                    </span>
                    <span className="block truncate font-geist-mono text-[11.5px] text-ink-faint">
                      {step.nodes}
                    </span>
                  </span>
                </li>
              );
            })}
          </ol>
          <div className="mt-6 flex flex-wrap gap-x-5 gap-y-2 text-[13px] text-ink-muted">
            <span className="inline-flex items-center gap-2">
              <span className="h-2 w-2 rounded-full bg-brand" />
              AI and rules
            </span>
            <span className="inline-flex items-center gap-2">
              <span className="h-2 w-2 rounded-full bg-human" />A person is involved
            </span>
          </div>
        </div>
      </div>

      {/* Steps */}
      <ol className="space-y-4 lg:col-span-7 lg:space-y-36 lg:py-12">
        {STEPS.map((step, i) => (
          <li
            key={step.title}
            ref={(el) => {
              refs.current[i] = el;
            }}
            data-index={i}
            className={cn(
              "border-t border-line pt-5 transition-opacity lg:border-t-0 lg:pt-0",
              reduced ? "" : "duration-300",
              "lg:opacity-50",
              i === active && "lg:opacity-100",
            )}
          >
            <div className="mb-2 flex items-center gap-2 text-[13px]">
              <span
                className={cn(
                  "font-semibold",
                  step.kind === "person" ? "text-human" : "text-brand",
                )}
              >
                Step {i + 1}
              </span>
              <span className="text-ink-muted">· {KIND_LABEL[step.kind]}</span>
            </div>
            <h3 className="mb-2 text-[22px] font-semibold leading-tight tracking-[-0.015em] text-ink sm:text-[26px]">
              {step.title}
            </h3>
            <p className="max-w-xl text-[16px] leading-relaxed text-ink-muted sm:text-[17px]">
              {step.text}
            </p>
            <p className="mt-3 text-[14px] text-ink/80">{step.detail}</p>
            <p className="mt-1 font-geist-mono text-[12px] text-ink-muted lg:hidden">
              {step.nodes}
            </p>
          </li>
        ))}
      </ol>
    </div>
  );
}
