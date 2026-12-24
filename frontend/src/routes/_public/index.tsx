import { createFileRoute, Link } from "@tanstack/react-router";
import {
  ArrowRight,
  Check,
  Globe,
  Mail,
  MessageSquare,
  Minus,
  Server,
  UserRound,
} from "lucide-react";
import { TicketTrace } from "@/dashboards/public/components/landing/TicketTrace";
import { WorkflowSection } from "@/dashboards/public/components/landing/WorkflowSection";
import { KnowledgeDemo } from "@/dashboards/public/components/landing/KnowledgeDemo";
import { ApprovalDemo } from "@/dashboards/public/components/landing/ApprovalDemo";
import { DeveloperSection } from "@/dashboards/public/components/landing/DeveloperSection";

export const Route = createFileRoute("/_public/")({
  head: () => ({
    meta: [
      { title: "RelayAI · AI customer support infrastructure for your product" },
      {
        name: "description",
        content:
          "RelayAI drafts answers to your customers' questions from your own documents, inside your product, and brings your team in when it matters.",
      },
    ],
  }),
  component: PublicHomePage,
});

/* ── Content ─────────────────────────────────────────────────────────────── */

const WITHOUT = [
  "A chatbot guesses when your documents don't have the answer.",
  "Every question lands in a queue someone has to read from scratch.",
  "Support lives in a separate tool, outside your product.",
];

const WITH = [
  "Answers are drafted from your own documents, with the sources shown.",
  "Your team approves in one click. Risky tickets reach a person with a note.",
  "It runs inside your application, through an API.",
];

const CHANNELS = [
  { icon: Server, label: "Your app", detail: "REST API" },
  { icon: Globe, label: "Website widget", detail: "One script tag" },
  { icon: Mail, label: "Support email", detail: "Inbound email" },
];

const HOW_STEPS = [
  {
    title: "Connect",
    text: "Create an organization and an API key, then send tickets from your backend, your widget or your inbox.",
  },
  {
    title: "Teach",
    text: "Upload your help articles, policies and guides. RelayAI indexes them for your organization only.",
  },
  {
    title: "Review",
    text: "Proposals arrive in your team's queue. What you approve is sent, and your app is told by webhook.",
  },
];

const KNOWLEDGE_POINTS = [
  "PDF, Word, Markdown and plain-text files",
  "Searched only within your organization",
  "New versions replace old ones without downtime",
  "Every answer cites the document and page it came from",
];

const CONTROLS = [
  { title: "Choose where AI starts", text: "Turn the AI on per channel: widget, email or API." },
  {
    title: "Approval on every reply",
    text: "Nothing reaches a customer until a person approves it.",
  },
  {
    title: "People for hard cases",
    text: "Angry, sensitive or suspicious tickets go to your team with a note, never an AI answer.",
  },
];

const SECURITY = [
  {
    title: "Your data stays separate",
    text: "Tickets, documents, search and webhooks are scoped to one organization, tested company against company.",
  },
  {
    title: "Roles for your team",
    text: "Owner, admin, developer and viewer, each with its own permissions.",
  },
  {
    title: "Keys you control",
    text: "Shown once, stored hashed, rotate or revoke them at any time.",
  },
  {
    title: "Test and live kept apart",
    text: "Test keys and test tickets never mix with production data or quota.",
  },
  {
    title: "Signed webhooks",
    text: "Every event is signed with a timestamp so your app can verify where it came from.",
  },
  {
    title: "A record of decisions",
    text: "Each AI run, proposal and approval is recorded with who did what and when.",
  },
];

/* ── Shared bits ─────────────────────────────────────────────────────────── */

const primaryDark =
  "inline-flex min-h-11 items-center justify-center gap-2 rounded-lg bg-brand px-5 text-[15px] font-medium text-on-brand transition-colors duration-150 hover:bg-brand-hover focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand focus-visible:ring-offset-2 focus-visible:ring-offset-page";
const secondaryDark =
  "inline-flex min-h-11 items-center justify-center gap-2 rounded-lg border border-line-strong px-5 text-[15px] font-medium text-ink transition-colors duration-150 hover:border-line-strong hover:bg-raised focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand";

function SectionHeading({ title, text, id }: { title: string; text?: string; id?: string }) {
  return (
    <div className="mb-10 max-w-2xl sm:mb-14">
      <h2
        id={id}
        className="text-[30px] font-semibold leading-[1.08] tracking-[-0.03em] text-ink sm:text-[40px] lg:text-[44px]"
      >
        {title}
      </h2>
      {text && (
        <p className="mt-4 text-[17px] leading-relaxed text-ink-muted sm:text-[18px]">{text}</p>
      )}
    </div>
  );
}

/** Organic curves behind the hero: a few slow dots travelling along them stand for information moving. */
function HeroCurves() {
  const paths = [
    "M-40 520 C 220 420, 380 640, 640 520 S 1060 360, 1480 470",
    "M-40 600 C 260 520, 420 700, 700 610 S 1100 470, 1480 560",
    "M-40 160 C 300 260, 520 60, 820 170 S 1200 300, 1480 180",
  ];
  return (
    <svg
      aria-hidden="true"
      className="pointer-events-none absolute inset-0 h-full w-full"
      viewBox="0 0 1440 760"
      preserveAspectRatio="xMidYMid slice"
      fill="none"
    >
      {paths.map((d) => (
        <path key={d} d={d} stroke="var(--pt-brand)" strokeOpacity="0.07" strokeWidth="1" />
      ))}
      {paths.map((d) => (
        <path
          key={d + "f"}
          d={d}
          className="landing-flow-line"
          stroke="var(--pt-brand)"
          strokeOpacity="0.2"
          strokeWidth="1.5"
          strokeLinecap="round"
        />
      ))}
    </svg>
  );
}

/* ── Page ────────────────────────────────────────────────────────────────── */

function PublicHomePage() {
  return (
    <div className="font-geist text-ink">
      {/* 1. Hero */}
      <section
        className="relative -mt-16 overflow-hidden bg-page pt-16 text-ink"
        aria-labelledby="hero-title"
      >
        <HeroCurves />
        <div className="relative mx-auto grid max-w-[1240px] grid-cols-1 items-center gap-12 px-4 pb-20 pt-14 sm:px-6 sm:pt-20 lg:grid-cols-12 lg:gap-14 lg:px-8 lg:pb-28 lg:pt-24">
          <div className="lg:col-span-6">
            <h1
              id="hero-title"
              className="text-[40px] font-semibold leading-[1.04] tracking-[-0.035em] text-ink sm:text-[52px] lg:text-[54px] xl:text-[60px]"
            >
              Customer support that moves at the speed of your business.
            </h1>
            <p className="mt-6 max-w-xl text-[17px] leading-relaxed text-ink-muted sm:text-[19px]">
              AI agents that understand your business, answer customer questions from your own
              knowledge, and bring your team in when it matters.
            </p>
            <div className="mt-8 flex flex-col gap-3 xs:flex-row">
              <Link to="/signup" className={primaryDark}>
                Get started
                <ArrowRight className="h-4 w-4" />
              </Link>
              <a href="#how-it-works" className={secondaryDark}>
                Explore the platform
              </a>
            </div>
            <ul className="mt-8 flex flex-col gap-2 text-[14px] text-ink-muted sm:flex-row sm:flex-wrap sm:gap-x-6">
              {[
                "Works through your own API",
                "A person approves every reply",
                "Data kept separate per company",
              ].map((t) => (
                <li key={t} className="flex items-center gap-2">
                  <Check className="h-3.5 w-3.5 text-brand" aria-hidden="true" />
                  {t}
                </li>
              ))}
            </ul>
          </div>
          <div className="min-w-0 lg:col-span-6">
            <TicketTrace />
          </div>
        </div>
      </section>

      {/* 2. Problem and solution */}
      <section
        className="border-t border-line bg-page py-20 sm:py-28"
        aria-labelledby="problem-title"
      >
        <div className="mx-auto max-w-[1240px] px-4 sm:px-6 lg:px-8">
          <SectionHeading
            id="problem-title"
            title="AI support shouldn't make you choose between speed and trust."
            text="Most tools either answer everything automatically and hope for the best, or leave your team doing all the work. RelayAI drafts, checks and asks."
          />
          <div className="grid grid-cols-1 border-t border-line md:grid-cols-2">
            <div className="py-8 md:border-r md:border-line md:pr-12">
              <h3 className="mb-5 text-[15px] font-medium text-ink-muted">Without RelayAI</h3>
              <ul className="space-y-4">
                {WITHOUT.map((t) => (
                  <li key={t} className="flex gap-3 text-[17px] leading-snug text-ink-muted">
                    <Minus className="mt-1 h-4 w-4 flex-none text-ink-faint" aria-hidden="true" />
                    {t}
                  </li>
                ))}
              </ul>
            </div>
            <div className="border-t border-line py-8 md:border-t-0 md:pl-12">
              <h3 className="mb-5 text-[15px] font-medium text-brand">With RelayAI</h3>
              <ul className="space-y-4">
                {WITH.map((t) => (
                  <li key={t} className="flex gap-3 text-[17px] leading-snug text-ink">
                    <Check className="mt-1 h-4 w-4 flex-none text-brand" aria-hidden="true" />
                    {t}
                  </li>
                ))}
              </ul>
            </div>
          </div>
        </div>
      </section>

      {/* 3. How RelayAI works */}
      <section
        id="how-it-works"
        className="scroll-mt-16 border-t border-line bg-page py-20 sm:py-28"
        aria-labelledby="how-title"
      >
        <div className="mx-auto max-w-[1240px] px-4 sm:px-6 lg:px-8">
          <SectionHeading
            id="how-title"
            title="Your app sends the ticket. Your team makes the call."
            text="RelayAI sits between the places your customers write and the people who support them."
          />

          {/* Where RelayAI sits */}
          <div className="grid grid-cols-1 items-stretch gap-4 lg:grid-cols-[minmax(0,1fr)_56px_minmax(0,1.15fr)_56px_minmax(0,1fr)] lg:gap-0">
            <div className="space-y-2">
              <div className="mb-1 text-[13px] text-ink-muted">Customers write in</div>
              {CHANNELS.map(({ icon: Icon, label, detail }) => (
                <div
                  key={label}
                  className="flex items-center gap-3 rounded-lg border border-line bg-raised px-4 py-3"
                >
                  <Icon className="h-4 w-4 flex-none text-ink-muted" aria-hidden="true" />
                  <span className="text-[15px] text-ink">{label}</span>
                  <span className="ml-auto text-[13px] text-ink-muted">{detail}</span>
                </div>
              ))}
            </div>
            <FlowConnector />
            <div className="flex flex-col justify-center rounded-xl border border-brand/40 bg-brand-soft p-6 text-ink">
              <div className="mb-4 flex items-center gap-2">
                <span className="h-2 w-2 rounded-full bg-brand" aria-hidden="true" />
                <span className="text-[17px] font-semibold">RelayAI</span>
              </div>
              <ul className="space-y-2.5 text-[14px] text-ink/80">
                <li>Your organization&apos;s rules and settings</li>
                <li>Your documents, searched for each ticket</li>
                <li>A workflow that drafts, checks and decides who should act</li>
              </ul>
            </div>
            <FlowConnector />
            <div className="space-y-2">
              <div className="mb-1 text-[13px] text-ink-muted">Then</div>
              <div className="rounded-lg border border-human/35 bg-human-soft px-4 py-3">
                <div className="flex items-center gap-2 text-[15px] text-ink">
                  <UserRound className="h-4 w-4 text-human" aria-hidden="true" />
                  Your team approves
                </div>
                <p className="mt-1 text-[13px] text-ink-muted">
                  In the RelayAI portal: approve, edit or reject.
                </p>
              </div>
              <div className="rounded-lg border border-line bg-raised px-4 py-3">
                <div className="flex items-center gap-2 text-[15px] text-ink">
                  <MessageSquare className="h-4 w-4 text-brand" aria-hidden="true" />
                  The customer gets the reply
                </div>
                <p className="mt-1 text-[13px] text-ink-muted">
                  Your app hears about it by webhook.
                </p>
              </div>
            </div>
          </div>

          <ol className="mt-16 grid grid-cols-1 gap-x-12 gap-y-8 border-t border-line pt-10 md:grid-cols-3">
            {HOW_STEPS.map((s, i) => (
              <li key={s.title}>
                <div className="mb-3 flex items-center gap-3">
                  <span className="flex h-7 w-7 items-center justify-center rounded-full bg-brand-soft text-[13px] font-semibold text-brand">
                    {i + 1}
                  </span>
                  <h3 className="text-[19px] font-semibold tracking-[-0.01em] text-ink">
                    {s.title}
                  </h3>
                </div>
                <p className="text-[16px] leading-relaxed text-ink-muted">{s.text}</p>
              </li>
            ))}
          </ol>
        </div>
      </section>

      {/* 4. AI agent capabilities */}
      <section
        id="capabilities"
        className="scroll-mt-16 border-t border-line bg-page py-20 sm:py-28"
        aria-labelledby="capabilities-title"
      >
        <div className="mx-auto max-w-[1240px] px-4 sm:px-6 lg:px-8">
          <SectionHeading
            id="capabilities-title"
            title="What the AI agent does with every ticket."
            text="Seven steps, in the same order every time. The model does the reading and writing; fixed rules decide what is allowed."
          />
          <WorkflowSection />
        </div>
      </section>

      {/* 5. Knowledge and RAG */}
      <section
        className="border-t border-line bg-page py-20 sm:py-28"
        aria-labelledby="knowledge-title"
      >
        <div className="mx-auto grid max-w-[1240px] grid-cols-1 items-center gap-12 px-4 sm:px-6 lg:grid-cols-12 lg:gap-16 lg:px-8">
          <div className="lg:col-span-5">
            <h2
              id="knowledge-title"
              className="text-[30px] font-semibold leading-[1.08] tracking-[-0.03em] text-ink sm:text-[40px] lg:text-[44px]"
            >
              Answers from your own knowledge.
            </h2>
            <p className="mt-4 text-[17px] leading-relaxed text-ink-muted sm:text-[18px]">
              Upload the documents your team already uses. Each ticket is matched to the passages
              that answer it, and when nothing relevant is found, RelayAI says so instead of
              guessing.
            </p>
            <ul className="mt-8 space-y-3 border-t border-line pt-6">
              {KNOWLEDGE_POINTS.map((t) => (
                <li key={t} className="flex gap-3 text-[16px] text-ink">
                  <Check className="mt-1 h-4 w-4 flex-none text-brand" aria-hidden="true" />
                  {t}
                </li>
              ))}
            </ul>
          </div>
          <div className="min-w-0 lg:col-span-7">
            <KnowledgeDemo />
            <p className="mt-2 text-[12px] text-ink-muted">Sample documents.</p>
          </div>
        </div>
      </section>

      {/* 6. Human and AI collaboration */}
      <section className="border-t border-line bg-page py-20 sm:py-28" aria-labelledby="team-title">
        <div className="mx-auto grid max-w-[1240px] grid-cols-1 items-center gap-12 px-4 sm:px-6 lg:grid-cols-12 lg:gap-16 lg:px-8">
          <div className="order-2 min-w-0 lg:order-1 lg:col-span-7">
            <ApprovalDemo />
            <p className="mt-2 text-[12px] text-ink-muted">Sample tickets.</p>
          </div>
          <div className="order-1 lg:order-2 lg:col-span-5">
            <h2
              id="team-title"
              className="text-[30px] font-semibold leading-[1.08] tracking-[-0.03em] text-ink sm:text-[40px] lg:text-[44px]"
            >
              The AI knows when to ask a person.
            </h2>
            <p className="mt-4 text-[17px] leading-relaxed text-ink-muted sm:text-[18px]">
              RelayAI does the reading, searching and writing. Your team keeps the final word, and
              sees the sources behind every draft.
            </p>
            <dl className="mt-8 divide-y divide-line border-y border-line">
              {CONTROLS.map((c) => (
                <div key={c.title} className="py-4">
                  <dt className="text-[16px] font-medium text-ink">{c.title}</dt>
                  <dd className="mt-1 text-[15px] leading-relaxed text-ink-muted">{c.text}</dd>
                </div>
              ))}
            </dl>
          </div>
        </div>
      </section>

      {/* 7. Developer experience and APIs */}
      <section
        id="developers"
        className="scroll-mt-16 border-t border-line bg-page py-20 text-ink sm:py-28"
        aria-labelledby="dev-title"
      >
        <div className="mx-auto max-w-[1240px] px-4 sm:px-6 lg:px-8">
          <div className="mb-12 max-w-2xl sm:mb-14">
            <h2
              id="dev-title"
              className="text-[30px] font-semibold leading-[1.08] tracking-[-0.03em] text-ink sm:text-[40px] lg:text-[44px]"
            >
              Three calls to a working integration.
            </h2>
            <p className="mt-4 text-[17px] leading-relaxed text-ink-muted sm:text-[18px]">
              A versioned REST API, scoped keys and signed webhooks. Your backend stays in charge of
              your customers.
            </p>
          </div>
          <DeveloperSection />
        </div>
      </section>

      {/* 8. Security and organizational control */}
      <section
        className="border-t border-line bg-page py-20 sm:py-28"
        aria-labelledby="security-title"
      >
        <div className="mx-auto max-w-[1240px] px-4 sm:px-6 lg:px-8">
          <div className="flex flex-col justify-between gap-6 md:flex-row md:items-end">
            <SectionHeading
              id="security-title"
              title="Built for more than one company from day one."
              text="Every organization on RelayAI is isolated from every other, and every action is accounted for."
            />
            <Link
              to="/docs/security"
              className="mb-10 inline-flex min-h-11 flex-none items-center gap-1.5 text-[15px] font-medium text-brand hover:underline sm:mb-14"
            >
              Security details
              <ArrowRight className="h-4 w-4" />
            </Link>
          </div>
          <dl className="grid grid-cols-1 gap-x-12 border-t border-line sm:grid-cols-2 lg:grid-cols-3">
            {SECURITY.map((s) => (
              <div key={s.title} className="border-b border-line py-6">
                <dt className="flex items-center gap-2.5 text-[17px] font-medium text-ink">
                  <span className="h-1.5 w-1.5 rounded-full bg-brand" aria-hidden="true" />
                  {s.title}
                </dt>
                <dd className="mt-2 text-[15px] leading-relaxed text-ink-muted">{s.text}</dd>
              </div>
            ))}
          </dl>
        </div>
      </section>

      {/* 9. Final CTA (the footer, 10, continues the same dark band) */}
      <section className="border-t border-line bg-page-alt text-ink" aria-labelledby="cta-title">
        <div className="mx-auto max-w-[1240px] px-4 py-20 text-center sm:px-6 sm:py-28 lg:px-8">
          <h2
            id="cta-title"
            className="mx-auto max-w-3xl text-[32px] font-semibold leading-[1.06] tracking-[-0.03em] sm:text-[48px]"
          >
            Put your first ticket through RelayAI.
          </h2>
          <p className="mx-auto mt-5 max-w-xl text-[17px] leading-relaxed text-ink-muted sm:text-[18px]">
            Create an organization, upload a few documents and send a test ticket. It takes a few
            minutes.
          </p>
          <div className="mt-8 flex flex-col justify-center gap-3 xs:flex-row">
            <Link to="/signup" className={primaryDark}>
              Get started
              <ArrowRight className="h-4 w-4" />
            </Link>
            <Link to="/docs/quickstart" className={secondaryDark}>
              Read the quickstart
            </Link>
          </div>
        </div>
      </section>
    </div>
  );
}

/** Arrow between the columns of the "where RelayAI sits" diagram. */
function FlowConnector() {
  return (
    <div className="flex items-center justify-center py-1 lg:py-0" aria-hidden="true">
      <svg className="h-8 w-8 rotate-90 lg:h-6 lg:w-14 lg:rotate-0" viewBox="0 0 56 24" fill="none">
        <path d="M2 12 H50" stroke="var(--pt-line-strong)" strokeWidth="1.5" />
        <path
          d="M44 6 L52 12 L44 18"
          stroke="var(--pt-line-strong)"
          strokeWidth="1.5"
          fill="none"
        />
        <circle cx="10" cy="12" r="3" fill="var(--pt-brand)" className="landing-enter" />
      </svg>
    </div>
  );
}
