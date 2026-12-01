import { createFileRoute } from "@tanstack/react-router";

export const Route = createFileRoute("/_public/terms")({
  head: () => ({
    meta: [{ title: "Terms of Service — RelayAI" }],
  }),
  component: TermsPage,
});

function TermsPage() {
  return (
    <div className="mx-auto max-w-3xl px-4 py-14 sm:px-6 sm:py-20 lg:px-8 space-y-6">
      <h1 className="text-3xl font-semibold tracking-tight text-[#191919]">Terms of Service</h1>
      <p className="text-xs text-[#696969]">RelayAI developer platform terms</p>
      <div className="space-y-4 text-sm leading-relaxed text-[#696969]">
        <p>
          By creating a RelayAI organization account, you agree to keep API credentials confidential
          in server-side environments and use the API within your organization&apos;s configured
          plan limits.
        </p>
        <p>
          You retain ownership of all knowledge base documents and support ticket data submitted by
          your organization.
        </p>
        <p>
          RelayAI is provided on an as-is basis during active development; do not rely on unverified
          service-level commitments until formally published.
        </p>
      </div>
    </div>
  );
}
