import { Link } from "@tanstack/react-router";

export function PublicFooter() {
  return (
    <footer className="border-t border-[#E6E3DD] bg-[#F7F6F2] text-[#191919]">
      <div className="mx-auto max-w-6xl px-4 py-12 sm:px-6 lg:px-8">
        <div className="grid grid-cols-2 gap-8 md:grid-cols-6">
          <div className="col-span-2 space-y-3">
            <Link
              to="/"
              className="inline-flex items-center gap-2 text-sm font-semibold tracking-[0.08em]"
            >
              <span className="flex h-6 w-6 items-center justify-center rounded border border-[#E6E3DD] bg-white font-mono text-[11px] font-semibold text-[#9C3D32]">
                R
              </span>
              RELAYAI
            </Link>
            <p className="max-w-xs text-sm leading-relaxed text-[#696969]">
              Intelligent support infrastructure for modern applications.
            </p>
          </div>

          <div className="space-y-3">
            <h3 className="text-xs font-semibold uppercase tracking-wider text-[#191919]">
              Product
            </h3>
            <ul className="space-y-2 text-sm text-[#696969]">
              <li>
                <Link to="/" className="hover:text-[#191919] transition-colors">
                  Overview
                </Link>
              </li>
              <li>
                <a href="/#how-it-works" className="hover:text-[#191919] transition-colors">
                  How it works
                </a>
              </li>
              <li>
                <Link to="/pricing" className="hover:text-[#191919] transition-colors">
                  Pricing
                </Link>
              </li>
            </ul>
          </div>

          <div className="space-y-3">
            <h3 className="text-xs font-semibold uppercase tracking-wider text-[#191919]">
              Developers
            </h3>
            <ul className="space-y-2 text-sm text-[#696969]">
              <li>
                <Link to="/docs" className="hover:text-[#191919] transition-colors">
                  Documentation
                </Link>
              </li>
              <li>
                <Link to="/docs/quickstart" className="hover:text-[#191919] transition-colors">
                  Quickstart
                </Link>
              </li>
              <li>
                <Link to="/docs/api-reference" className="hover:text-[#191919] transition-colors">
                  API Reference
                </Link>
              </li>
            </ul>
          </div>

          <div className="space-y-3">
            <h3 className="text-xs font-semibold uppercase tracking-wider text-[#191919]">
              Company
            </h3>
            <ul className="space-y-2 text-sm text-[#696969]">
              <li>
                <Link to="/about" className="hover:text-[#191919] transition-colors">
                  About
                </Link>
              </li>
              <li>
                <Link to="/contact" className="hover:text-[#191919] transition-colors">
                  Contact
                </Link>
              </li>
            </ul>
          </div>

          <div className="space-y-3">
            <h3 className="text-xs font-semibold uppercase tracking-wider text-[#191919]">Legal</h3>
            <ul className="space-y-2 text-sm text-[#696969]">
              <li>
                <Link to="/privacy" className="hover:text-[#191919] transition-colors">
                  Privacy Policy
                </Link>
              </li>
              <li>
                <Link to="/terms" className="hover:text-[#191919] transition-colors">
                  Terms of Service
                </Link>
              </li>
            </ul>
          </div>
        </div>

        <div className="mt-10 flex flex-col items-start justify-between gap-3 border-t border-[#E6E3DD] pt-6 text-xs text-[#696969] sm:flex-row sm:items-center">
          <p>© {new Date().getFullYear()} RelayAI. All rights reserved.</p>
          <p>API-first customer support infrastructure.</p>
        </div>
      </div>
    </footer>
  );
}
