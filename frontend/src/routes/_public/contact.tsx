import { createFileRoute, Link } from "@tanstack/react-router";

export const Route = createFileRoute("/_public/contact")({
  head: () => ({
    meta: [{ title: "Contact — RelayAI" }],
  }),
  component: ContactPage,
});

function ContactPage() {
  return (
    <div className="mx-auto max-w-3xl px-4 py-14 sm:px-6 sm:py-20 lg:px-8 space-y-6">
      <h1 className="text-3xl font-semibold tracking-tight text-ink">Contact RelayAI</h1>
      <p className="text-base leading-relaxed text-ink-muted">
        Questions about enterprise limits, custom integrations, or onboarding? Reach the RelayAI
        engineering team through your workspace administrator or review our developer documentation.
      </p>
      <div className="rounded-xl border border-line bg-raised p-6 space-y-3 text-sm">
        <div className="font-medium text-ink">Support &amp; Technical Inquiries</div>
        <p className="text-ink-muted">
          Email: <span className="font-mono text-ink">support@relayai.io</span>
        </p>
        <p className="text-xs text-ink-muted">
          For API integration issues, please include your organization ID and the request ID from
          server logs when available.
        </p>
      </div>
      <div>
        <Link to="/docs" className="text-sm font-medium text-brand hover:underline">
          Browse API documentation
        </Link>
      </div>
    </div>
  );
}
