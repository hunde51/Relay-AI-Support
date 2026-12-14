import { createFileRoute } from "@tanstack/react-router";
import { CodeBlock } from "@/dashboards/public/components/CodeBlock";

export const Route = createFileRoute("/_public/docs/security")({
  head: () => ({
    meta: [
      { title: "Security — RelayAI Docs" },
      {
        name: "description",
        content:
          "Implemented credential storage, tenant isolation, and webhook signature verification.",
      },
    ],
  }),
  component: SecurityDocsPage,
});

function SecurityDocsPage() {
  return (
    <div className="space-y-8">
      <header className="space-y-3 border-b border-[#E6E3DD] pb-6">
        <div className="font-mono text-xs font-medium uppercase tracking-wider text-[#9C3D32]">
          Reference
        </div>
        <h1 className="text-3xl font-semibold tracking-tight text-[#191919]">Security</h1>
        <p className="text-base leading-relaxed text-[#696969]">
          Overview of the authentication, isolation, and verification controls implemented in
          RelayAI today.
        </p>
      </header>

      <section id="credential-handling" className="space-y-3">
        <h2 className="text-xl font-semibold text-[#191919]">API key &amp; password storage</h2>
        <ul className="list-disc space-y-2 pl-5 text-sm leading-relaxed text-[#696969]">
          <li>
            <strong className="text-[#191919]">API keys:</strong> Full secrets are returned once
            upon creation or rotation and stored in the database as SHA-256 digests alongside an
            8-character prefix.
          </li>
          <li>
            <strong className="text-[#191919]">User passwords:</strong> Hashed with bcrypt via
            passlib before persistence.
          </li>
          <li>
            <strong className="text-[#191919]">Password reset tokens:</strong> High-entropy tokens
            are stored as SHA-256 hashes, expire in 30 minutes, and are invalidated after a single
            use.
          </li>
        </ul>
      </section>

      <section id="tenant-isolation" className="space-y-3">
        <h2 className="text-xl font-semibold text-[#191919]">Company-level data isolation</h2>
        <p className="text-sm leading-relaxed text-[#696969]">
          External <code className="font-mono text-xs">/v1/*</code> routes resolve the active{" "}
          <code className="font-mono text-xs">organization_id</code> exclusively from the verified{" "}
          <code className="font-mono text-xs">X-API-Key</code> record—never from request body
          fields. Ticket reads verify that{" "}
          <code className="font-mono text-xs">ticket.organization_id</code> matches the API
          key&apos;s organization, and knowledge retrieval applies Qdrant payload filters on{" "}
          <code className="font-mono text-xs">organization_id</code>.
        </p>
      </section>

      <section id="webhook-signatures" className="space-y-3">
        <h2 className="text-xl font-semibold text-[#191919]">Webhook signature verification</h2>
        <p className="text-sm leading-relaxed text-[#696969]">
          Outgoing webhooks include <code className="font-mono text-xs">X-RelayAI-Signature</code>{" "}
          formatted as <code className="font-mono text-xs">sha256=&lt;hex&gt;</code>, computed with
          HMAC-SHA256 over the raw JSON payload using your endpoint&apos;s secret. Verify the digest
          with a constant-time comparison before processing events:
        </p>
        <CodeBlock
          title="Python — Verify X-RelayAI-Signature"
          language="python"
          code={`import hashlib
import hmac

def verify_signature(secret: str, raw_body: bytes, header_sig: str) -> bool:
    expected = "sha256=" + hmac.new(
        secret.encode(), raw_body, hashlib.sha256
    ).hexdigest()
    return hmac.compare_digest(expected, header_sig)`}
        />
      </section>

      <section id="client-guidance" className="space-y-3">
        <h2 className="text-xl font-semibold text-[#191919]">Keeping secrets off public clients</h2>
        <p className="text-sm leading-relaxed text-[#696969]">
          Never ship <code className="font-mono text-xs">relayai_live_…</code> or{" "}
          <code className="font-mono text-xs">relayai_test_…</code> API keys inside browser
          bundles, mobile binaries, or public repositories. Route requests from your frontend to
          your own backend, and let your backend authenticate to RelayAI.
        </p>
      </section>
    </div>
  );
}
