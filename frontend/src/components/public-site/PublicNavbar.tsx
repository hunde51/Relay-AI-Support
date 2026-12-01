import { useEffect, useState } from "react";
import { Link, useRouterState } from "@tanstack/react-router";
import { Menu, X, ArrowRight } from "lucide-react";
import { useAuth } from "@/lib/auth";
import { cn } from "@/lib/utils";

const NAV_ITEMS = [
  { label: "Product", href: "/#capabilities", matchPrefix: "" },
  { label: "How it works", href: "/#how-it-works", matchPrefix: "" },
  { label: "Documentation", to: "/docs" as const, matchPrefix: "/docs" },
  { label: "Pricing", to: "/pricing" as const, matchPrefix: "/pricing" },
];

export function PublicNavbar() {
  const [scrolled, setScrolled] = useState(false);
  const [mobileOpen, setMobileOpen] = useState(false);
  const pathname = useRouterState({ select: (s) => s.location.pathname });
  const auth = useAuth();

  useEffect(() => {
    const onScroll = () => setScrolled(window.scrollY > 12);
    onScroll();
    window.addEventListener("scroll", onScroll, { passive: true });
    return () => window.removeEventListener("scroll", onScroll);
  }, []);

  useEffect(() => {
    setMobileOpen(false);
  }, [pathname]);

  useEffect(() => {
    if (!mobileOpen) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setMobileOpen(false);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [mobileOpen]);

  return (
    <header
      className={cn(
        "sticky top-0 z-40 border-b transition-colors duration-200",
        scrolled
          ? "border-[#E6E3DD] bg-[#F7F6F2]/95 backdrop-blur-md"
          : "border-transparent bg-[#F7F6F2]/80 backdrop-blur-sm",
      )}
    >
      <div className="mx-auto flex h-16 max-w-6xl items-center justify-between px-4 sm:px-6 lg:px-8">
        <Link
          to="/"
          className="inline-flex items-center gap-2.5 text-[#191919] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#9C3D32] rounded-md"
        >
          <span
            aria-hidden="true"
            className="flex h-7 w-7 items-center justify-center rounded-md border border-[#E6E3DD] bg-white font-mono text-xs font-semibold text-[#9C3D32]"
          >
            R
          </span>
          <span className="text-sm font-semibold tracking-[0.08em]">RELAYAI</span>
        </Link>

        <nav aria-label="Main navigation" className="hidden md:flex items-center gap-7">
          {NAV_ITEMS.map((item) => {
            const active =
              item.matchPrefix &&
              (pathname === item.matchPrefix || pathname.startsWith(item.matchPrefix + "/"));
            if (item.to) {
              return (
                <Link
                  key={item.label}
                  to={item.to}
                  className={cn(
                    "relative py-1 text-sm transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#9C3D32] rounded",
                    active ? "font-medium text-[#191919]" : "text-[#696969] hover:text-[#191919]",
                  )}
                >
                  {item.label}
                  {active && (
                    <span className="absolute inset-x-0 -bottom-0.5 h-[1.5px] bg-[#9C3D32]" />
                  )}
                </Link>
              );
            }
            return (
              <a
                key={item.label}
                href={item.href}
                className="py-1 text-sm text-[#696969] transition-colors hover:text-[#191919] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#9C3D32] rounded"
              >
                {item.label}
              </a>
            );
          })}
        </nav>

        <div className="hidden md:flex items-center gap-3">
          {auth.token ? (
            <Link
              to="/dashboard"
              className="inline-flex items-center gap-1.5 rounded-md bg-[#191919] px-3.5 py-2 text-sm font-medium text-white transition-colors hover:bg-[#2E2E2E] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#9C3D32]"
            >
              Open Dashboard
              <ArrowRight className="h-3.5 w-3.5" />
            </Link>
          ) : (
            <>
              <Link
                to="/login"
                className="px-3 py-2 text-sm font-medium text-[#696969] transition-colors hover:text-[#191919] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#9C3D32] rounded-md"
              >
                Sign in
              </Link>
              <Link
                to="/signup"
                className="inline-flex items-center gap-1.5 rounded-md bg-[#9C3D32] px-3.5 py-2 text-sm font-medium text-white transition-colors hover:bg-[#843228] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#9C3D32] focus-visible:ring-offset-2 focus-visible:ring-offset-[#F7F6F2]"
              >
                Get started
                <ArrowRight className="h-3.5 w-3.5" />
              </Link>
            </>
          )}
        </div>

        <button
          type="button"
          onClick={() => setMobileOpen((v) => !v)}
          aria-expanded={mobileOpen}
          aria-controls="public-mobile-menu"
          aria-label={mobileOpen ? "Close navigation menu" : "Open navigation menu"}
          className="md:hidden inline-flex h-9 w-9 items-center justify-center rounded-md border border-[#E6E3DD] bg-white text-[#191919] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#9C3D32]"
        >
          {mobileOpen ? <X className="h-4 w-4" /> : <Menu className="h-4 w-4" />}
        </button>
      </div>

      {mobileOpen && (
        <div
          id="public-mobile-menu"
          className="md:hidden border-t border-[#E6E3DD] bg-[#F7F6F2] px-4 py-4 space-y-3"
        >
          <nav aria-label="Mobile navigation" className="flex flex-col space-y-1">
            {NAV_ITEMS.map((item) =>
              item.to ? (
                <Link
                  key={item.label}
                  to={item.to}
                  onClick={() => setMobileOpen(false)}
                  className="rounded-md px-3 py-2 text-sm font-medium text-[#191919] hover:bg-[#EFECE5]"
                >
                  {item.label}
                </Link>
              ) : (
                <a
                  key={item.label}
                  href={item.href}
                  onClick={() => setMobileOpen(false)}
                  className="rounded-md px-3 py-2 text-sm font-medium text-[#191919] hover:bg-[#EFECE5]"
                >
                  {item.label}
                </a>
              ),
            )}
          </nav>
          <div className="flex flex-col gap-2 border-t border-[#E6E3DD] pt-3">
            {auth.token ? (
              <Link
                to="/dashboard"
                onClick={() => setMobileOpen(false)}
                className="inline-flex items-center justify-center gap-1.5 rounded-md bg-[#191919] px-3.5 py-2.5 text-sm font-medium text-white"
              >
                Open Dashboard
                <ArrowRight className="h-3.5 w-3.5" />
              </Link>
            ) : (
              <>
                <Link
                  to="/login"
                  onClick={() => setMobileOpen(false)}
                  className="inline-flex items-center justify-center rounded-md border border-[#E6E3DD] bg-white px-3.5 py-2 text-sm font-medium text-[#191919]"
                >
                  Sign in
                </Link>
                <Link
                  to="/signup"
                  onClick={() => setMobileOpen(false)}
                  className="inline-flex items-center justify-center gap-1.5 rounded-md bg-[#9C3D32] px-3.5 py-2.5 text-sm font-medium text-white"
                >
                  Get started
                  <ArrowRight className="h-3.5 w-3.5" />
                </Link>
              </>
            )}
          </div>
        </div>
      )}
    </header>
  );
}
