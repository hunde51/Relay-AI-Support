import { createFileRoute, Link } from "@tanstack/react-router";
import {
  ArrowRight,
  BookOpen,
  Building2,
  Check,
  Code2,
  Cpu,
  FileText,
  KeyRound,
  Layers,
  ShieldCheck,
  Terminal,
} from "lucide-react";
import { HeroApiDemo } from "@/dashboards/public/components/HeroApiDemo";
import { IntegrationDiagram } from "@/dashboards/public/components/IntegrationDiagram";
import { DeveloperExperienceSection } from "@/dashboards/public/components/DeveloperExperienceSection";
import { FaqAccordion } from "@/dashboards/public/components/FaqAccordion";
import { PUBLIC_PLANS } from "@/dashboards/public/content/plans";

export const Route = createFileRoute("/_public/")({
  head: () => ({
    meta: [
      { title: "RelayAI — Intelligent support, built into your product" },
      {
        name: "description",
        content:
          "Connect your application to RelayAI and build intelligent customer support experiences using your company's own knowledge.",
      },
    ],
  }),
  component: PublicHomePage,
});

const CAPABILITIES = [
  {
    title: "AI Support API",
    description:
      "Integrate support intake and status workflows into your existing applications through authenticated HTTP endpoints.",
    status: "v1 ticket endpoints live · /v1 answers planned",
    icon: Terminal,
  },
  {
    title: "Knowledge Retrieval",
    description:
      "Ground support workflows in company-specific information indexed per organization with vector filtering.",
    status: "Workspace retrieval live · /v1 endpoint planned",
    icon: BookOpen,
  },
  {
    title: "Document Intelligence",
    description:
      "Upload .txt, .md, and .pdf company documents with chunking, SHA-256 deduplication, and citation metadata.",
    status: "Available in workspace",
    icon: FileText,
  },
  {
    title: "Developer Integration",
    description:
      "Connect your backend with scoped X-API-Key credentials, key rotation, and HMAC-signed outgoing webhooks.",
    status: "Available today",
    icon: Code2,
  },
];

const HOW_IT_WORKS = [
  {
    step: "01",
    title: "Connect",
    description:
      "Integrate RelayAI into your application's backend using our versioned API and scoped keys.",
    previewLabel: "Header",
    previewCode: "X-API-Key: relay_live_9a4f...",
  },
  {
    step: "02",
    title: "Configure",
    description:
      "Upload your company's documents, set approval thresholds, and register webhook endpoints.",
    previewLabel: "Knowledge",
    previewCode: "billing_policy.pdf · chunked & indexed",
  },
  {
    step: "03",
    title: "Build",
    description:
      "Route support requests from your own product UI and handle structured responses and events.",
    previewLabel: "Webhook",
    previewCode: "X-RelayAI-Event: ticket.resolved",
  },
];

const BENEFITS = [
  {
    title: "Designed for existing applications",
    description:
      "Keep your own product UI, customer accounts, and backend workflows while delegating support operations to RelayAI.",
    icon: Layers,
  },
  {
    title: "Company-specific knowledge",
    description:
      "Responses and ticket triage reference your organization's uploaded documents instead of generic templates.",
    icon: BookOpen,
  },
  {
    title: "API-first architecture",
    description:
      "Predictable JSON payloads, scoped API credentials, and webhook notifications built for server-to-server integration.",
    icon: Cpu,
  },
  {
    title: "Company-level data isolation",
    description:
      "API keys resolve strictly to their owning organization, and vector search filters chunks by organization_id.",
    icon: Building2,
  },
  {
    title: "Developer-friendly security",
    description:
      "Secrets are shown once on creation, hashed with SHA-256 at rest, and rotated or revoked without downtime.",
    icon: KeyRound,
  },
  {
    title: "Human-in-the-loop controls",
    description:
      "High-risk or sensitive categories require human approval before executing customer-facing actions.",
    icon: ShieldCheck,
  },
];

function PublicHomePage() {
  return (
    <div>
      {/* 1. Hero + 2. Hero API demonstration */}
      <section className="border-b border-[#E6E3DD] py-16 sm:py-24">
        <div className="mx-auto grid max-w-6xl grid-cols-1 items-center gap-12 px-4 sm:px-6 lg:grid-cols-12 lg:px-8">
          <div className="lg:col-span-6 space-y-6">
            <div className="inline-flex items-center gap-2 rounded-full border border-[#E6E3DD] bg-white px-3 py-1 font-mono text-[11px] font-medium uppercase tracking-[0.12em] text-[#9C3D32]">
              AI Support Infrastructure
            </div>
            <h1 className="text-3xl font-semibold tracking-tight text-[#191919] sm:text-4xl lg:text-[42px] lg:leading-[1.15]">
              Intelligent support, built into your product.
            </h1>
            <p className="max-w-xl text-base leading-relaxed text-[#696969]">
              Connect your application to RelayAI and build intelligent customer support experiences
              using your company&apos;s own knowledge.
            </p>
            <div className="flex flex-wrap items-center gap-3 pt-1">
              <Link
                to="/signup"
                className="inline-flex items-center gap-2 rounded-md bg-[#9C3D32] px-5 py-2.5 text-sm font-medium text-white transition-colors hover:bg-[#843228] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#9C3D32] focus-visible:ring-offset-2 focus-visible:ring-offset-[#F7F6F2]"
              >
                Get started
                <ArrowRight className="h-4 w-4" />
              </Link>
              <Link
                to="/docs"
                className="inline-flex items-center gap-2 rounded-md border border-[#E6E3DD] bg-white px-5 py-2.5 text-sm font-medium text-[#191919] transition-colors hover:border-[#CFCAC0] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#9C3D32]"
              >
                Read the documentation
                <ArrowRight className="h-4 w-4 text-[#696969]" />
              </Link>
            </div>
          </div>

          <div className="lg:col-span-6">
            <HeroApiDemo />
          </div>
        </div>
      </section>

      {/* 3. Integration overview */}
      <section id="integration" className="border-b border-[#E6E3DD] py-16 sm:py-20">
        <div className="mx-auto grid max-w-6xl grid-cols-1 items-center gap-10 px-4 sm:px-6 lg:grid-cols-12 lg:px-8">
          <div className="lg:col-span-5 space-y-4">
            <h2 className="text-2xl font-semibold tracking-tight text-[#191919] sm:text-3xl">
              One API. Your application. Smarter support.
            </h2>
            <p className="text-sm leading-relaxed text-[#696969] sm:text-base">
              RelayAI connects your application with intelligent support capabilities powered by
              your company&apos;s knowledge—without forcing your end users out of your product.
            </p>
            <ul className="space-y-2.5 pt-2 text-sm text-[#191919]">
              <li className="flex items-start gap-2.5">
                <Check className="mt-0.5 h-4 w-4 shrink-0 text-[#23865B]" />
                <span>Your backend owns customer identity and API credentials.</span>
              </li>
              <li className="flex items-start gap-2.5">
                <Check className="mt-0.5 h-4 w-4 shrink-0 text-[#23865B]" />
                <span>RelayAI scopes every request, document, and event to your organization.</span>
              </li>
            </ul>
          </div>
          <div className="lg:col-span-7">
            <IntegrationDiagram />
          </div>
        </div>
      </section>

      {/* 4. Product capabilities */}
      <section id="capabilities" className="border-b border-[#E6E3DD] py-16 sm:py-20">
        <div className="mx-auto max-w-6xl px-4 sm:px-6 lg:px-8 space-y-10">
          <div className="max-w-2xl space-y-2">
            <h2 className="text-2xl font-semibold tracking-tight text-[#191919] sm:text-3xl">
              Everything you need to build intelligent support.
            </h2>
            <p className="text-sm text-[#696969] sm:text-base">
              Core building blocks for backend support intake, knowledge indexing, and controlled AI
              workflows.
            </p>
          </div>

          <div className="grid grid-cols-1 gap-5 sm:grid-cols-2 lg:grid-cols-4">
            {CAPABILITIES.map((cap) => {
              const Icon = cap.icon;
              return (
                <div
                  key={cap.title}
                  className="public-card-lift group flex flex-col justify-between rounded-xl border border-[#E6E3DD] bg-white p-6"
                >
                  <div className="space-y-3">
                    <div className="flex h-9 w-9 items-center justify-center rounded-lg border border-[#E6E3DD] bg-[#F7F6F2] text-[#9C3D32] transition-colors group-hover:border-[#9C3D32]/40">
                      <Icon className="h-4 w-4" aria-hidden="true" />
                    </div>
                    <h3 className="text-base font-semibold text-[#191919]">{cap.title}</h3>
                    <p className="text-sm leading-relaxed text-[#696969]">{cap.description}</p>
                  </div>
                  <p className="mt-5 border-t border-[#E6E3DD] pt-3 font-mono text-[11px] text-[#696969]">
                    {cap.status}
                  </p>
                </div>
              );
            })}
          </div>
        </div>
      </section>

      {/* 5. Developer experience */}
      <section className="border-b border-[#E6E3DD] py-16 sm:py-20">
        <div className="mx-auto max-w-6xl px-4 sm:px-6 lg:px-8 space-y-8">
          <div className="max-w-2xl space-y-2">
            <h2 className="text-2xl font-semibold tracking-tight text-[#191919] sm:text-3xl">
              Built for developers. Easy to integrate.
            </h2>
            <p className="text-sm text-[#696969] sm:text-base">
              Start integrating RelayAI into your backend with clear documentation and familiar HTTP
              workflows.
            </p>
          </div>
          <DeveloperExperienceSection />
        </div>
      </section>

      {/* 6. How it works */}
      <section id="how-it-works" className="border-b border-[#E6E3DD] py-16 sm:py-20">
        <div className="mx-auto max-w-6xl px-4 sm:px-6 lg:px-8 space-y-10">
          <div className="max-w-2xl space-y-2">
            <h2 className="text-2xl font-semibold tracking-tight text-[#191919] sm:text-3xl">
              From integration to intelligent support.
            </h2>
            <p className="text-sm text-[#696969] sm:text-base">
              Three straightforward steps to connect your product backend.
            </p>
          </div>

          <div className="grid grid-cols-1 gap-6 md:grid-cols-3">
            {HOW_IT_WORKS.map((item) => (
              <div
                key={item.step}
                className="flex flex-col justify-between rounded-xl border border-[#E6E3DD] bg-white p-6 space-y-5"
              >
                <div className="space-y-2.5">
                  <div className="font-mono text-xs font-semibold text-[#9C3D32]">
                    {item.step} — {item.title.toUpperCase()}
                  </div>
                  <h3 className="text-lg font-semibold text-[#191919]">{item.title}</h3>
                  <p className="text-sm leading-relaxed text-[#696969]">{item.description}</p>
                </div>
                <div className="rounded-md border border-[#E6E3DD] bg-[#F7F6F2] px-3 py-2">
                  <div className="text-[10px] font-medium uppercase tracking-wider text-[#696969]">
                    {item.previewLabel}
                  </div>
                  <div className="mt-0.5 truncate font-mono text-xs text-[#191919]">
                    {item.previewCode}
                  </div>
                </div>
              </div>
            ))}
          </div>
        </div>
      </section>

      {/* 7. Product benefits */}
      <section className="border-b border-[#E6E3DD] py-16 sm:py-20">
        <div className="mx-auto max-w-6xl px-4 sm:px-6 lg:px-8 space-y-10">
          <div className="max-w-2xl space-y-2">
            <h2 className="text-2xl font-semibold tracking-tight text-[#191919] sm:text-3xl">
              Why engineering teams use RelayAI.
            </h2>
            <p className="text-sm text-[#696969] sm:text-base">
              Built around multi-tenant isolation, verified schemas, and human oversight.
            </p>
          </div>

          <div className="grid grid-cols-1 gap-6 sm:grid-cols-2 lg:grid-cols-3">
            {BENEFITS.map((b) => {
              const Icon = b.icon;
              return (
                <div
                  key={b.title}
                  className="space-y-2 rounded-xl border border-[#E6E3DD] bg-white p-5"
                >
                  <Icon className="h-4 w-4 text-[#9C3D32]" aria-hidden="true" />
                  <h3 className="text-sm font-semibold text-[#191919]">{b.title}</h3>
                  <p className="text-sm leading-relaxed text-[#696969]">{b.description}</p>
                </div>
              );
            })}
          </div>
        </div>
      </section>

      {/* 8. Pricing summary */}
      <section className="border-b border-[#E6E3DD] py-16 sm:py-20">
        <div className="mx-auto max-w-6xl px-4 sm:px-6 lg:px-8 space-y-8">
          <div className="flex flex-col justify-between gap-4 sm:flex-row sm:items-end">
            <div className="space-y-2">
              <h2 className="text-2xl font-semibold tracking-tight text-[#191919] sm:text-3xl">
                Transparent plan tiers.
              </h2>
              <p className="text-sm text-[#696969] sm:text-base">
                Configured platform quotas per organization. Public billing rates are configurable
                and not yet finalized.
              </p>
            </div>
            <Link
              to="/pricing"
              className="inline-flex items-center gap-1.5 text-sm font-medium text-[#9C3D32] hover:underline"
            >
              View full plan details
              <ArrowRight className="h-4 w-4" />
            </Link>
          </div>

          <div className="grid grid-cols-1 gap-5 md:grid-cols-3">
            {PUBLIC_PLANS.map((plan) => (
              <div
                key={plan.id}
                className={`rounded-xl border bg-white p-6 flex flex-col justify-between ${
                  plan.highlighted ? "border-[#9C3D32]/50" : "border-[#E6E3DD]"
                }`}
              >
                <div className="space-y-3">
                  <div className="flex items-center justify-between">
                    <h3 className="text-base font-semibold text-[#191919]">{plan.name}</h3>
                    <span className="rounded bg-[#F7F6F2] px-2 py-0.5 font-mono text-[11px] text-[#696969]">
                      {plan.id}
                    </span>
                  </div>
                  <p className="text-xs font-medium text-[#9C3D32]">{plan.priceLabel}</p>
                  <p className="text-sm text-[#696969]">{plan.description}</p>
                  <ul className="space-y-1.5 border-t border-[#E6E3DD] pt-3 text-xs text-[#191919]">
                    <li>{plan.limits.monthlyTickets}</li>
                    <li>{plan.limits.apiRateLimit}</li>
                    <li>{plan.limits.knowledgeDocs}</li>
                  </ul>
                </div>
                <Link
                  to={plan.ctaTo}
                  className={`mt-6 inline-flex items-center justify-center rounded-md px-4 py-2 text-sm font-medium transition-colors ${
                    plan.highlighted
                      ? "bg-[#9C3D32] text-white hover:bg-[#843228]"
                      : "border border-[#E6E3DD] bg-[#F7F6F2] text-[#191919] hover:bg-[#EFECE5]"
                  }`}
                >
                  {plan.ctaLabel}
                </Link>
              </div>
            ))}
          </div>
        </div>
      </section>

      {/* 9. FAQ */}
      <section className="border-b border-[#E6E3DD] py-16 sm:py-20">
        <div className="mx-auto max-w-3xl px-4 sm:px-6 lg:px-8 space-y-8">
          <div className="space-y-2 text-center">
            <h2 className="text-2xl font-semibold tracking-tight text-[#191919] sm:text-3xl">
              Frequently asked questions.
            </h2>
            <p className="text-sm text-[#696969]">
              Answers grounded in RelayAI&apos;s current API and workspace architecture.
            </p>
          </div>
          <FaqAccordion />
        </div>
      </section>

      {/* 10. Final CTA */}
      <section className="bg-[#EFECE5]/65 py-16 sm:py-20">
        <div className="mx-auto max-w-3xl px-4 text-center sm:px-6 lg:px-8 space-y-5">
          <h2 className="text-2xl font-semibold tracking-tight text-[#191919] sm:text-3xl">
            Build intelligent support into your application.
          </h2>
          <p className="text-sm text-[#696969] sm:text-base">
            Start building with RelayAI and bring intelligent support capabilities into your
            product.
          </p>
          <div className="pt-1">
            <Link
              to="/signup"
              className="inline-flex items-center gap-2 rounded-md bg-[#9C3D32] px-5 py-2.5 text-sm font-medium text-white transition-colors hover:bg-[#843228] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#9C3D32] focus-visible:ring-offset-2 focus-visible:ring-offset-[#EFECE5]"
            >
              Create your account
              <ArrowRight className="h-4 w-4" />
            </Link>
          </div>
        </div>
      </section>
    </div>
  );
}
