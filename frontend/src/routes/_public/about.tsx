import { createFileRoute, Link } from "@tanstack/react-router";

export const Route = createFileRoute("/_public/about")({
  head: () => ({
    meta: [{ title: "About — RelayAI" }],
  }),
  component: AboutPage,
});

function AboutPage() {
  return (
    <div className="mx-auto max-w-3xl px-4 py-14 sm:px-6 sm:py-20 lg:px-8 space-y-6">
      <h1 className="text-3xl font-semibold tracking-tight text-[#191919]">About RelayAI</h1>
      <p className="text-base leading-relaxed text-[#696969]">
        RelayAI is an API-first support infrastructure platform built for engineering teams that
        want intelligent support workflows embedded inside their own products rather than
        maintaining disconnected support tooling.
      </p>
      <p className="text-base leading-relaxed text-[#696969]">
        Organizations manage their own API keys, knowledge documents, approval policies, and
        webhooks while keeping customer data isolated per tenant.
      </p>
      <div className="pt-2 flex flex-wrap gap-4 text-sm font-medium">
        <Link to="/docs" className="text-[#9C3D32] hover:underline">
          Read the documentation
        </Link>
        <Link to="/signup" className="text-[#191919] hover:underline">
          Create an account
        </Link>
      </div>
    </div>
  );
}
