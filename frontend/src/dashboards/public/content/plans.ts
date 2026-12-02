export type PublicPlan = {
  id: "starter" | "pro" | "enterprise";
  name: string;
  priceLabel: string;
  targetAudience: string;
  description: string;
  highlighted?: boolean;
  limits: {
    monthlyTickets: string;
    apiRateLimit: string;
    knowledgeDocs: string;
  };
  features: string[];
  ctaLabel: string;
  ctaTo: "/signup" | "/contact";
};

/**
 * Limits reflect the actual configured defaults in
 * `backend/app/services/billing_service.py` (`PLAN_LIMITS`).
 * Public pricing and self-serve Stripe checkout are not finalized yet.
 */
export const PUBLIC_PLANS: PublicPlan[] = [
  {
    id: "starter",
    name: "Starter",
    priceLabel: "Configurable (pricing not yet published)",
    targetAudience: "Early product integrations & evaluation",
    description: "Default tier assigned when creating a new RelayAI organization.",
    limits: {
      monthlyTickets: "500 tickets / month",
      apiRateLimit: "100 API requests / minute",
      knowledgeDocs: "50 knowledge documents",
    },
    features: [
      "Company-scoped API keys (tickets:write, tickets:read)",
      "POST /v1/tickets and GET /v1/tickets/{ticket_id}",
      "Document ingestion for .txt, .md, and .pdf files",
      "HMAC-signed outgoing webhooks",
      "Monthly usage & limit tracking",
    ],
    ctaLabel: "Create Starter account",
    ctaTo: "/signup",
  },
  {
    id: "pro",
    name: "Pro",
    priceLabel: "Configurable (pricing not yet published)",
    targetAudience: "Growing SaaS applications with production support volume",
    description:
      "Higher monthly ticket capacity, faster API throughput, and expanded knowledge storage.",
    highlighted: true,
    limits: {
      monthlyTickets: "5,000 tickets / month",
      apiRateLimit: "500 API requests / minute",
      knowledgeDocs: "500 knowledge documents",
    },
    features: [
      "Everything in Starter",
      "10x monthly ticket quota (5,000 / mo)",
      "5x API rate limit (500 req / min)",
      "Up to 500 indexed knowledge documents",
      "Team member invitations and role-based access",
    ],
    ctaLabel: "Get started",
    ctaTo: "/signup",
  },
  {
    id: "enterprise",
    name: "Enterprise",
    priceLabel: "Custom configuration",
    targetAudience: "High-volume products requiring custom limits and rollout support",
    description: "Highest configured plan defaults with per-organization limit overrides.",
    limits: {
      monthlyTickets: "50,000 tickets / month",
      apiRateLimit: "2,000 API requests / minute",
      knowledgeDocs: "5,000 knowledge documents",
    },
    features: [
      "Everything in Pro",
      "50,000 monthly ticket default (overridable per organization)",
      "2,000 req / min default API rate limit",
      "5,000 knowledge document capacity",
      "Custom limit configuration via organization settings",
    ],
    ctaLabel: "Contact us",
    ctaTo: "/contact",
  },
];
