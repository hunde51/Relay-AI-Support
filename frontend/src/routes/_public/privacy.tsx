import { createFileRoute } from "@tanstack/react-router";

export const Route = createFileRoute("/_public/privacy")({
  head: () => ({
    meta: [{ title: "Privacy Policy — RelayAI" }],
  }),
  component: PrivacyPage,
});

function PrivacyPage() {
  return (
    <div className="mx-auto max-w-3xl px-4 py-14 sm:px-6 sm:py-20 lg:px-8 space-y-6">
      <h1 className="text-3xl font-semibold tracking-tight text-[#191919]">Privacy Policy</h1>
      <p className="text-xs text-[#696969]">Effective notice for the RelayAI developer platform</p>
      <div className="space-y-4 text-sm leading-relaxed text-[#696969]">
        <p>
          RelayAI stores account details (name, work email, organization name, and bcrypt-hashed
          passwords), API key metadata (SHA-256 hashes and prefixes), support tickets, and uploaded
          knowledge documents strictly scoped to your organization.
        </p>
        <p>
          API keys are never stored in plaintext. Password reset tokens are stored only as SHA-256
          hashes and expire after single use or timeout.
        </p>
        <p>
          For questions regarding data deletion or workspace records, contact{" "}
          <span className="font-mono text-[#191919]">support@relayai.io</span>.
        </p>
      </div>
    </div>
  );
}
