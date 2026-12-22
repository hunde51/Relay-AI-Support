import { Link } from "@tanstack/react-router";
import { RelayAIMark } from "./PublicNavbar";

type FooterLink = { label: string; to?: string; href?: string };

const COLUMNS: { title: string; links: FooterLink[] }[] = [
  {
    title: "Product",
    links: [
      { label: "Overview", to: "/" },
      { label: "How it works", href: "/#how-it-works" },
      { label: "Pricing", to: "/pricing" },
    ],
  },
  {
    title: "Developers",
    links: [
      { label: "Documentation", to: "/docs" },
      { label: "Quickstart", to: "/docs/quickstart" },
      { label: "API reference", to: "/docs/api-reference" },
      { label: "Security", to: "/docs/security" },
    ],
  },
  {
    title: "Company",
    links: [
      { label: "About", to: "/about" },
      { label: "Contact", to: "/contact" },
    ],
  },
  {
    title: "Legal",
    links: [
      { label: "Privacy policy", to: "/privacy" },
      { label: "Terms of service", to: "/terms" },
    ],
  },
];

const linkClass =
  "rounded text-[14px] text-night-mute transition-colors duration-150 hover:text-ivory focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sage";

export function PublicFooter() {
  return (
    <footer className="border-t border-night-rule bg-forest font-geist text-ivory">
      <div className="mx-auto max-w-[1240px] px-4 py-14 sm:px-6 lg:px-8">
        <div className="grid grid-cols-2 gap-10 md:grid-cols-6">
          <div className="col-span-2 space-y-3">
            <Link
              to="/"
              className="inline-flex items-center gap-2.5 rounded-md focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sage"
            >
              <RelayAIMark dark />
              <span className="text-[17px] font-semibold tracking-[-0.02em]">RelayAI</span>
            </Link>
            <p className="max-w-xs text-[14px] leading-relaxed text-night-mute">
              AI customer support infrastructure for your product.
            </p>
          </div>

          {COLUMNS.map((col) => (
            <div key={col.title} className="space-y-3">
              <h3 className="text-[14px] font-medium text-ivory">{col.title}</h3>
              <ul className="space-y-2">
                {col.links.map((l) => (
                  <li key={l.label}>
                    {l.to ? (
                      <Link to={l.to} className={linkClass}>
                        {l.label}
                      </Link>
                    ) : (
                      <a href={l.href} className={linkClass}>
                        {l.label}
                      </a>
                    )}
                  </li>
                ))}
              </ul>
            </div>
          ))}
        </div>

        <div className="mt-12 flex flex-col items-start justify-between gap-3 border-t border-night-rule pt-6 text-[13px] text-night-mute sm:flex-row sm:items-center">
          <p>© {new Date().getFullYear()} RelayAI. All rights reserved.</p>
          <p>Every organization&apos;s data kept separate.</p>
        </div>
      </div>
    </footer>
  );
}
