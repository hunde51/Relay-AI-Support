import { useState } from "react";
import { ChevronDown } from "lucide-react";

const FAQ_ITEMS = [
  {
    q: "What is RelayAI?",
    a: "RelayAI is an API-first support infrastructure platform. Customer companies integrate RelayAI into their own backends to ingest support requests, organize company knowledge, and run human-reviewed AI workflows.",
  },
  {
    q: "How does RelayAI integrate with my application?",
    a: "Your backend creates an API key inside your RelayAI organization and calls versioned HTTP endpoints such as POST /v1/tickets and GET /v1/tickets/{ticket_id} using the X-API-Key header.",
  },
  {
    q: "Do I need my own backend?",
    a: "Yes, for API key integrations. Secret API keys carry organization permissions and must remain in your server environment or secret manager rather than browser or mobile client code.",
  },
  {
    q: "Can RelayAI use my company's knowledge?",
    a: "Yes. Organizations can upload .txt, .md, and .pdf documents into their workspace knowledge base, index chunks with embeddings, and ground AI support drafts in that content. Direct /v1 knowledge endpoints are planned for a future release.",
  },
  {
    q: "Where should I store my API credentials?",
    a: "Store API keys in server-side environment variables or a secret manager (such as AWS Secrets Manager, Vault, or platform environment secrets). Keys are shown only once on creation and stored as SHA-256 hashes.",
  },
  {
    q: "How does company data isolation work?",
    a: "Every API key belongs to a single organization. Authenticated /v1 requests resolve the organization from the verified key in the database, never from a caller-supplied organization ID, and knowledge retrieval filters vectors by organization_id.",
  },
  {
    q: "How do I get started?",
    a: "Create a company account from the signup page, generate an API key in your workspace settings, and follow the Quickstart guide to send your first authenticated POST /v1/tickets request.",
  },
];

export function FaqAccordion() {
  const [openIdx, setOpenIdx] = useState<number | null>(0);

  return (
    <div className="divide-y divide-[#E6E3DD] rounded-xl border border-[#E6E3DD] bg-white">
      {FAQ_ITEMS.map((item, idx) => {
        const isOpen = openIdx === idx;
        const panelId = `faq-panel-${idx}`;
        const btnId = `faq-btn-${idx}`;
        return (
          <div key={item.q}>
            <h3>
              <button
                id={btnId}
                type="button"
                aria-expanded={isOpen}
                aria-controls={panelId}
                onClick={() => setOpenIdx(isOpen ? null : idx)}
                className="flex w-full items-center justify-between gap-4 px-5 py-4 text-left text-sm font-medium text-[#191919] transition-colors hover:bg-[#F7F6F2]/60 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-[#9C3D32]"
              >
                <span>{item.q}</span>
                <ChevronDown
                  className={`h-4 w-4 shrink-0 text-[#696969] transition-transform duration-200 ${
                    isOpen ? "rotate-180" : ""
                  }`}
                  aria-hidden="true"
                />
              </button>
            </h3>
            {isOpen && (
              <div
                id={panelId}
                role="region"
                aria-labelledby={btnId}
                className="px-5 pb-4 text-sm leading-relaxed text-[#696969]"
              >
                {item.a}
              </div>
            )}
          </div>
        );
      })}
    </div>
  );
}
