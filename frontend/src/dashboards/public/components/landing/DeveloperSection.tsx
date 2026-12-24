import { useState } from "react";
import { Link } from "@tanstack/react-router";
import { ArrowRight } from "lucide-react";
import { CodeBlock } from "@/dashboards/public/components/CodeBlock";
import { cn } from "@/lib/utils";

/**
 * Developer experience: one consistent example across three calls.
 * Field names, headers and the key prefix match the backend (/v1 API, webhook_service).
 */

const CREATE = {
  curl: {
    language: "bash" as const,
    code: `curl https://api.relayai.io/v1/tickets \\
  -H "X-API-Key: $RELAYAI_API_KEY" \\
  -H "Idempotency-Key: 6f1c0d2e-order-1042" \\
  -H "Content-Type: application/json" \\
  -d '{
    "title": "Billing email on a sent invoice",
    "message": "Can I change the billing email on an invoice that was already sent?",
    "category": "billing"
  }'`,
  },
  python: {
    language: "python" as const,
    code: `import os, httpx

ticket = httpx.post(
    "https://api.relayai.io/v1/tickets",
    headers={
        "X-API-Key": os.environ["RELAYAI_API_KEY"],
        "Idempotency-Key": "6f1c0d2e-order-1042",
    },
    json={
        "title": "Billing email on a sent invoice",
        "message": "Can I change the billing email on an invoice that was already sent?",
        "category": "billing",
    },
).json()`,
  },
  node: {
    language: "javascript" as const,
    code: `const res = await fetch("https://api.relayai.io/v1/tickets", {
  method: "POST",
  headers: {
    "X-API-Key": process.env.RELAYAI_API_KEY,
    "Idempotency-Key": "6f1c0d2e-order-1042",
    "Content-Type": "application/json",
  },
  body: JSON.stringify({
    title: "Billing email on a sent invoice",
    message: "Can I change the billing email on an invoice that was already sent?",
    category: "billing",
  }),
});
const ticket = await res.json();`,
  },
};

const WEBHOOK = `POST https://your-app.com/hooks/relayai
X-RelayAI-Event: ai.proposal.executed
X-RelayAI-Signature-V2: t=1766400000,v1=5f2b…

{
  "type": "ai.proposal.executed",
  "environment": "production",
  "data": {
    "proposal": {
      "ticket_id": "TKT-4F8A12",
      "type": "customer_reply",
      "status": "executed",
      "decision_mode": "human",
      "message_id": "MSG-91C2E0"
    }
  }
}`;

const MESSAGES = `GET /v1/tickets/TKT-4F8A12/messages

{
  "items": [
    { "sender_type": "customer", "body": "Can I change the billing email…" },
    { "sender_type": "ai", "body": "Yes. Open Settings → Billing…" }
  ],
  "total": 2, "page": 1, "pages": 1
}`;

type Lang = keyof typeof CREATE;
const LANGS: { id: Lang; label: string }[] = [
  { id: "curl", label: "cURL" },
  { id: "python", label: "Python" },
  { id: "node", label: "Node.js" },
];

const FACTS = [
  "Test and live keys (relayai_test_…, relayai_live_…), each limited to the scopes you choose",
  "Idempotency-Key on ticket creation, so a retry never opens a second ticket",
  "Signed webhooks with a timestamp, retried on failure",
  "AI events carry ids and states only, never the AI's text",
];

export function DeveloperSection() {
  const [lang, setLang] = useState<Lang>("curl");

  return (
    <div className="grid grid-cols-1 gap-10 lg:grid-cols-12 lg:gap-14">
      <div className="lg:col-span-5">
        <ol className="space-y-6">
          {[
            [
              "Send the ticket",
              "From your backend, with your API key. RelayAI starts working on it if AI is on for the API channel.",
            ],
            [
              "Hear when it's done",
              "Your endpoint gets a signed event when a proposal is created, and again when your team has sent it.",
            ],
            [
              "Show the reply in your app",
              "Read the conversation as the customer sees it. Internal notes never appear.",
            ],
          ].map(([title, text], i) => (
            <li key={title} className="grid grid-cols-[28px_minmax(0,1fr)] gap-3">
              <span className="mt-0.5 flex h-7 w-7 items-center justify-center rounded-full border border-line text-[13px] text-brand">
                {i + 1}
              </span>
              <div>
                <h3 className="text-[18px] font-medium text-ink">{title}</h3>
                <p className="mt-1 text-[15px] leading-relaxed text-ink-muted">{text}</p>
              </div>
            </li>
          ))}
        </ol>
        <ul className="mt-8 space-y-2.5 border-t border-line pt-6 text-[14px] text-ink/80">
          {FACTS.map((f) => (
            <li key={f} className="flex gap-2.5">
              <span
                className="mt-[9px] h-1.5 w-1.5 flex-none rounded-full bg-brand"
                aria-hidden="true"
              />
              {f}
            </li>
          ))}
        </ul>
        <div className="mt-8 flex flex-wrap gap-3">
          <Link
            to="/docs/quickstart"
            className="inline-flex min-h-11 items-center gap-2 rounded-lg bg-brand px-4 text-[15px] font-medium text-on-brand transition-colors duration-150 hover:bg-brand-hover focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand focus-visible:ring-offset-2 focus-visible:ring-offset-page"
          >
            Read the quickstart
            <ArrowRight className="h-4 w-4" />
          </Link>
          <Link
            to="/docs/api-reference"
            className="inline-flex min-h-11 items-center gap-2 rounded-lg border border-line px-4 text-[15px] text-ink transition-colors duration-150 hover:border-line-strong focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand"
          >
            API reference
          </Link>
        </div>
      </div>

      <div className="min-w-0 space-y-4 lg:col-span-7">
        <div>
          <div
            role="tablist"
            aria-label="Language"
            className="mb-2 inline-flex rounded-lg border border-line p-1"
          >
            {LANGS.map((l) => (
              <button
                key={l.id}
                type="button"
                role="tab"
                aria-selected={lang === l.id}
                onClick={() => setLang(l.id)}
                className={cn(
                  "min-h-9 rounded-md px-3 text-[13px] transition-colors duration-150 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand",
                  lang === l.id ? "bg-raised-2 text-ink" : "text-ink-muted hover:text-ink",
                )}
              >
                {l.label}
              </button>
            ))}
          </div>
          <CodeBlock
            key={lang}
            title="1 · Create a ticket"
            language={CREATE[lang].language}
            code={CREATE[lang].code}
          />
        </div>
        <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
          <CodeBlock title="2 · Webhook to your app" language="http" code={WEBHOOK} />
          <CodeBlock title="3 · Read the reply" language="http" code={MESSAGES} />
        </div>
      </div>
    </div>
  );
}
