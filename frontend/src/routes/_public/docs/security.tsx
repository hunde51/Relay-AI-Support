import { createFileRoute } from "@tanstack/react-router";
import { CodeBlock } from "@/dashboards/public/components/CodeBlock";

export const Route = createFileRoute("/_public/docs/security")({
  head: () => ({
    meta: [
      { title: "Security — RelayAI Docs" },
      {
        name: "description",
        content:
          "Implemented credential storage, tenant isolation, and webhook delivery and signature verification.",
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
        <h2 className="text-xl font-semibold text-[#191919]">Webhooks</h2>
        <p className="text-sm leading-relaxed text-[#696969]">
          Register endpoints in Settings → Webhooks (portal only; the{" "}
          <code className="font-mono text-xs">webhooks:*</code> API scopes are reserved). URLs must
          use <code className="font-mono text-xs">https</code>, carry no user name or password, and
          resolve only to public addresses; private, loopback, link-local and cloud-metadata
          addresses are refused when you save the URL and again before every delivery. Redirects are
          not followed. Each endpoint receives production events, test-key events, or both.
        </p>

        <h3 className="text-base font-semibold text-[#191919]">Events</h3>
        <p className="text-sm leading-relaxed text-[#696969]">
          <code className="font-mono text-xs">ticket.created</code>,{" "}
          <code className="font-mono text-xs">ticket.updated</code> (every change),{" "}
          <code className="font-mono text-xs">ticket.resolved</code>,{" "}
          <code className="font-mono text-xs">ticket.closed</code>,{" "}
          <code className="font-mono text-xs">ticket.reopened</code>,{" "}
          <code className="font-mono text-xs">ticket.assigned</code> and{" "}
          <code className="font-mono text-xs">ticket.escalated</code>. The specific events are sent
          next to <code className="font-mono text-xs">ticket.updated</code>. The Test button sends{" "}
          <code className="font-mono text-xs">webhook.test</code>.
        </p>
        <p className="text-sm leading-relaxed text-[#696969]">
          <code className="font-mono text-xs">ai.proposal.created</code> is sent when the AI
          suggests an action, or a person edits one, and{" "}
          <code className="font-mono text-xs">ai.proposal.executed</code> when it was carried out.
          Their <code className="font-mono text-xs">data.proposal</code> holds ids, the type and the
          state, never the text. When the customer can see the result,{" "}
          <code className="font-mono text-xs">message_id</code> points to the message in{" "}
          <code className="font-mono text-xs">GET /v1/tickets/{"{ticket_id}"}/messages</code>.
        </p>
        <CodeBlock
          title="Payload (api_version 2026-12-15)"
          language="json"
          code={`{
  "id": "EVT-…",              // same for every endpoint and every retry
  "type": "ticket.updated",
  "api_version": "2026-12-15",
  "created_at": "2026-12-15T10:00:00Z",
  "organization_id": "ORG-…",
  "environment": "production",  // or "test"
  "data": {
    "ticket": { "id", "title", "status", "priority", "category", "source",
                "environment", "customer_id", "assignee_id", "sla_due_at",
                "created_at", "updated_at", "resolved_at", "closed_at" },
    "changes": { "priority": { "from": "medium", "to": "high" } }
  },
  "event": "ticket.updated", "ticket_id": "…", "status": "open"  // legacy keys
}`}
        />
        <p className="text-sm leading-relaxed text-[#696969]">
          Payloads never contain message bodies or customer names and emails; fetch details through
          the API when you need them.
        </p>

        <h3 className="text-base font-semibold text-[#191919]">Headers and signature</h3>
        <ul className="list-disc space-y-1 pl-5 text-sm leading-relaxed text-[#696969]">
          <li>
            <code className="font-mono text-xs">X-RelayAI-Event</code>,{" "}
            <code className="font-mono text-xs">X-RelayAI-Event-Id</code>,{" "}
            <code className="font-mono text-xs">X-RelayAI-Delivery-Id</code> (stable across
            retries), <code className="font-mono text-xs">X-RelayAI-Attempt</code>,{" "}
            <code className="font-mono text-xs">X-RelayAI-Timestamp</code> (unix seconds).
          </li>
          <li>
            <code className="font-mono text-xs">X-RelayAI-Signature-V2</code>:{" "}
            <code className="font-mono text-xs">t=&lt;timestamp&gt;,v1=&lt;hex&gt;</code>, the
            HMAC-SHA256 of{" "}
            <code className="font-mono text-xs">&lt;timestamp&gt;.&lt;raw body&gt;</code> keyed with
            your whole signing secret (<code className="font-mono text-xs">whsec_…</code>
            ). For 24 hours after a secret rotation the header carries two{" "}
            <code className="font-mono text-xs">v1=</code> values, new secret first.
          </li>
          <li>
            <code className="font-mono text-xs">X-RelayAI-Signature</code> (
            <code className="font-mono text-xs">sha256=</code> over the body only) is deprecated: it
            can&apos;t detect replays.
          </li>
        </ul>
        <CodeBlock
          title="Python — Verify X-RelayAI-Signature-V2"
          language="python"
          code={`import hashlib
import hmac
import time

TOLERANCE = 300  # seconds

def verify(secret: str, raw_body: bytes, header: str) -> bool:
    parts = [p.split("=", 1) for p in header.split(",") if "=" in p]
    ts = next((v for k, v in parts if k == "t"), None)
    if ts is None or abs(time.time() - int(ts)) > TOLERANCE:
        return False  # missing or stale timestamp: possible replay
    expected = hmac.new(
        secret.encode(), f"{ts}.".encode() + raw_body, hashlib.sha256
    ).hexdigest()
    return any(k == "v1" and hmac.compare_digest(v, expected) for k, v in parts)

# Then drop events whose X-RelayAI-Event-Id you have already processed.`}
        />

        <h3 className="text-base font-semibold text-[#191919]">Delivery and retries</h3>
        <ul className="list-disc space-y-1 pl-5 text-sm leading-relaxed text-[#696969]">
          <li>
            At-least-once: the same event can arrive more than once. Deduplicate on{" "}
            <code className="font-mono text-xs">X-RelayAI-Event-Id</code>.
          </li>
          <li>
            Order is not guaranteed. Compare{" "}
            <code className="font-mono text-xs">data.ticket.updated_at</code> (or{" "}
            <code className="font-mono text-xs">created_at</code>) and drop stale events.
          </li>
          <li>
            Answer with any 2xx within 10 seconds. Network errors, timeouts, 408, 429 (Retry-After
            honoured up to 1 hour) and 5xx are retried after 1 min, 5 min, 30 min, 2 h, 6 h, 12 h
            and 24 h: 8 attempts in total. Other 4xx and 3xx responses fail at once.
          </li>
          <li>
            An endpoint that has failed for 3 days (at least 20 failures in a row) is disabled; its
            pending deliveries are canceled. Resume it in Settings after fixing the receiver. Failed
            deliveries can be retried from the delivery history, kept for 30 days.
          </li>
        </ul>
      </section>

      <section id="client-guidance" className="space-y-3">
        <h2 className="text-xl font-semibold text-[#191919]">Keeping secrets off public clients</h2>
        <p className="text-sm leading-relaxed text-[#696969]">
          Never ship <code className="font-mono text-xs">relayai_live_…</code> or{" "}
          <code className="font-mono text-xs">relayai_test_…</code> API keys inside browser bundles,
          mobile binaries, or public repositories. Route requests from your frontend to your own
          backend, and let your backend authenticate to RelayAI.
        </p>
      </section>
    </div>
  );
}
