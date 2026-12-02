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
        <div className="font-mono text-xs font-medium uppercase tracking-[0.12em] text-[#9C3D32]">
          Plans &amp; Quotas
        </div>
        <h1 className="text-3xl font-semibold tracking-tight text-[#191919] sm:text-4xl">
          Predictable quotas per organization.
        </h1>
        <p className="text-base leading-relaxed text-[#696969]">
          Each RelayAI organization is assigned a plan tier with monthly ticket, API rate-limit, and
          knowledge document quotas.
        </p>
      </header>

      <div
        role="note"
        className="flex items-start gap-3 rounded-lg border border-[#E6E3DD] bg-white p-4 text-sm text-[#696969]"
      >
        <Info className="mt-0.5 h-4 w-4 shrink-0 text-[#9C3D32]" aria-hidden="true" />
        <p>
          <strong className="font-medium text-[#191919]">Configurable pricing notice:</strong>{" "}
          Self-serve checkout and final dollar pricing are not yet enabled. The quotas shown below
          reflect the active defaults configured in the RelayAI backend.
        </p>
      </div>

      <section className="grid grid-cols-1 gap-6 md:grid-cols-3">
        {PUBLIC_PLANS.map((plan) => (
          <div
            key={plan.id}
            className={`flex flex-col justify-between rounded-xl border bg-white p-6 sm:p-7 ${
              plan.highlighted ? "border-[#9C3D32]/60 shadow-xs" : "border-[#E6E3DD]"
            }`}
          >
            <div className="space-y-5">
              <div className="space-y-1.5">
                <div className="flex items-center justify-between">
                  <h2 className="text-lg font-semibold text-[#191919]">{plan.name}</h2>
                  {plan.highlighted && (
                    <span className="rounded-full border border-[#9C3D32]/30 bg-[#9C3D32]/10 px-2.5 py-0.5 text-[11px] font-medium text-[#9C3D32]">
                      Most capacity
                    </span>
                  )}
                </div>
                <p className="text-xs text-[#696969]">{plan.targetAudience}</p>
              </div>

              <div className="border-y border-[#E6E3DD] py-4">
                <div className="text-sm font-semibold text-[#191919]">{plan.priceLabel}</div>
                <p className="mt-1 text-xs text-[#696969]">{plan.description}</p>
              </div>

              <div className="space-y-2">
                <div className="text-xs font-semibold uppercase tracking-wider text-[#696969]">
                  Configured limits
                </div>
                <ul className="space-y-1.5 font-mono text-xs text-[#191919]">
                  <li>{plan.limits.monthlyTickets}</li>
                  <li>{plan.limits.apiRateLimit}</li>
                  <li>{plan.limits.knowledgeDocs}</li>
                </ul>
              </div>

              <div className="space-y-2.5">
                <div className="text-xs font-semibold uppercase tracking-wider text-[#696969]">
                  Included
                </div>
                <ul className="space-y-2 text-sm text-[#696969]">
                  {plan.features.map((feat) => (
                    <li key={feat} className="flex items-start gap-2">
                      <Check
                        className="mt-0.5 h-4 w-4 shrink-0 text-[#23865B]"
                        aria-hidden="true"
                      />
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
                  ? "bg-[#9C3D32] text-white hover:bg-[#843228]"
                  : "border border-[#E6E3DD] bg-[#F7F6F2] text-[#191919] hover:bg-[#EFECE5]"
              }`}
            >
              {plan.ctaLabel}
            </Link>
          </div>
        ))}
      </section>

      <section className="space-y-4">
        <h2 className="text-xl font-semibold text-[#191919]">Quota comparison</h2>
        <div className="overflow-x-auto rounded-xl border border-[#E6E3DD] bg-white">
          <table className="w-full text-left text-sm">
            <thead className="border-b border-[#E6E3DD] bg-[#F7F6F2] text-xs uppercase tracking-wider text-[#696969]">
              <tr>
                <th className="px-5 py-3 font-medium">Limit</th>
                <th className="px-5 py-3 font-medium">Starter</th>
                <th className="px-5 py-3 font-medium">Pro</th>
                <th className="px-5 py-3 font-medium">Enterprise</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-[#E6E3DD] text-[#191919]">
              <tr>
                <td className="px-5 py-3.5 text-[#696969]">Monthly tickets</td>
                <td className="px-5 py-3.5 font-mono text-xs">500</td>
                <td className="px-5 py-3.5 font-mono text-xs">5,000</td>
                <td className="px-5 py-3.5 font-mono text-xs">50,000</td>
              </tr>
              <tr>
                <td className="px-5 py-3.5 text-[#696969]">API rate limit</td>
                <td className="px-5 py-3.5 font-mono text-xs">100 req / min</td>
                <td className="px-5 py-3.5 font-mono text-xs">500 req / min</td>
                <td className="px-5 py-3.5 font-mono text-xs">2,000 req / min</td>
              </tr>
              <tr>
                <td className="px-5 py-3.5 text-[#696969]">Knowledge documents</td>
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
