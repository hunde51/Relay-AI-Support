import { createFileRoute, Link } from "@tanstack/react-router";
import { Check, Info } from "lucide-react";
import { PUBLIC_PLANS } from "@/dashboards/public/content/plans";

export const Route = createFileRoute("/_public/pricing")({
  head: () => ({
    meta: [
      { title: "Pricing — RelayAI" },
      {
        name: "description",
        content: "RelayAI organization plan tiers and configured quota limits.",
      },
    ],
  }),
  component: PricingPage,
});

function PricingPage() {
  return (
    <div className="mx-auto max-w-6xl px-4 py-14 sm:px-6 sm:py-20 lg:px-8 space-y-14">
      <header className="max-w-2xl space-y-3">
        <div className="font-mono text-xs font-medium uppercase tracking-[0.12em] text-brand">
          Plans &amp; Quotas
        </div>
        <h1 className="text-3xl font-semibold tracking-tight text-ink sm:text-4xl">
          Predictable quotas per organization.
        </h1>
        <p className="text-base leading-relaxed text-ink-muted">
          Each RelayAI organization is assigned a plan tier with monthly ticket, API rate-limit, and
          knowledge document quotas.
        </p>
      </header>

      <div
        role="note"
        className="flex items-start gap-3 rounded-lg border border-line bg-raised p-4 text-sm text-ink-muted"
      >
        <Info className="mt-0.5 h-4 w-4 shrink-0 text-brand" aria-hidden="true" />
        <p>
          <strong className="font-medium text-ink">Configurable pricing notice:</strong> Self-serve
          checkout and final dollar pricing are not yet enabled. The quotas shown below reflect the
          active defaults configured in the RelayAI backend.
        </p>
      </div>

      <section className="grid grid-cols-1 gap-6 md:grid-cols-3">
        {PUBLIC_PLANS.map((plan) => (
          <div
            key={plan.id}
            className={`flex flex-col justify-between rounded-xl border bg-raised p-6 sm:p-7 ${
              plan.highlighted ? "border-brand/60 shadow-xs" : "border-line"
            }`}
          >
            <div className="space-y-5">
              <div className="space-y-1.5">
                <div className="flex items-center justify-between">
                  <h2 className="text-lg font-semibold text-ink">{plan.name}</h2>
                  {plan.highlighted && (
                    <span className="rounded-full border border-brand/30 bg-brand/10 px-2.5 py-0.5 text-[11px] font-medium text-brand">
                      Most capacity
                    </span>
                  )}
                </div>
                <p className="text-xs text-ink-muted">{plan.targetAudience}</p>
              </div>

              <div className="border-y border-line py-4">
                <div className="text-sm font-semibold text-ink">{plan.priceLabel}</div>
                <p className="mt-1 text-xs text-ink-muted">{plan.description}</p>
              </div>

              <div className="space-y-2">
                <div className="text-xs font-semibold uppercase tracking-wider text-ink-muted">
                  Configured limits
                </div>
                <ul className="space-y-1.5 font-mono text-xs text-ink">
                  <li>{plan.limits.monthlyTickets}</li>
                  <li>{plan.limits.apiRateLimit}</li>
                  <li>{plan.limits.knowledgeDocs}</li>
                </ul>
              </div>

              <div className="space-y-2.5">
                <div className="text-xs font-semibold uppercase tracking-wider text-ink-muted">
                  Included
                </div>
                <ul className="space-y-2 text-sm text-ink-muted">
                  {plan.features.map((feat) => (
                    <li key={feat} className="flex items-start gap-2">
                      <Check className="mt-0.5 h-4 w-4 shrink-0 text-ok" aria-hidden="true" />
                      <span>{feat}</span>
                    </li>
                  ))}
                </ul>
              </div>
            </div>

            <Link
              to={plan.ctaTo}
              className={`mt-8 inline-flex items-center justify-center rounded-md px-4 py-2.5 text-sm font-medium transition-colors ${
                plan.highlighted
                  ? "bg-brand text-on-brand hover:bg-brand-hover"
                  : "border border-line bg-page text-ink hover:bg-page-alt"
              }`}
            >
              {plan.ctaLabel}
            </Link>
          </div>
        ))}
      </section>

      <section className="space-y-4">
        <h2 className="text-xl font-semibold text-ink">Quota comparison</h2>
        <div className="overflow-x-auto rounded-xl border border-line bg-raised">
          <table className="w-full text-left text-sm">
            <thead className="border-b border-line bg-page text-xs uppercase tracking-wider text-ink-muted">
              <tr>
                <th className="px-5 py-3 font-medium">Limit</th>
                <th className="px-5 py-3 font-medium">Starter</th>
                <th className="px-5 py-3 font-medium">Pro</th>
                <th className="px-5 py-3 font-medium">Enterprise</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-line text-ink">
              <tr>
                <td className="px-5 py-3.5 text-ink-muted">Monthly tickets</td>
                <td className="px-5 py-3.5 font-mono text-xs">500</td>
                <td className="px-5 py-3.5 font-mono text-xs">5,000</td>
                <td className="px-5 py-3.5 font-mono text-xs">50,000</td>
              </tr>
              <tr>
                <td className="px-5 py-3.5 text-ink-muted">API rate limit</td>
                <td className="px-5 py-3.5 font-mono text-xs">100 req / min</td>
                <td className="px-5 py-3.5 font-mono text-xs">500 req / min</td>
                <td className="px-5 py-3.5 font-mono text-xs">2,000 req / min</td>
              </tr>
              <tr>
                <td className="px-5 py-3.5 text-ink-muted">Knowledge documents</td>
                <td className="px-5 py-3.5 font-mono text-xs">50</td>
                <td className="px-5 py-3.5 font-mono text-xs">500</td>
                <td className="px-5 py-3.5 font-mono text-xs">5,000</td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>
    </div>
  );
}
