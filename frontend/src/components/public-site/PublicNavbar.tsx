import { useEffect, useState } from "react";
import { Link, useRouterState } from "@tanstack/react-router";
import { Menu, X, ArrowRight } from "lucide-react";
import { useAuth } from "@/lib/auth";
import { cn } from "@/lib/utils";
import { ThemeToggle } from "./ThemeToggle";

const NAV_ITEMS = [
  { label: "Product", href: "/#capabilities", matchPrefix: "" },
  { label: "How it works", href: "/#how-it-works", matchPrefix: "" },
  { label: "Developers", href: "/#developers", matchPrefix: "" },
  { label: "Documentation", to: "/docs" as const, matchPrefix: "/docs" },
  { label: "Pricing", to: "/pricing" as const, matchPrefix: "/pricing" },
];

/** RelayAI mark: a node on a line, the motif of the workflow diagrams. */
export function RelayAIMark() {
  return (
    <span
      aria-hidden="true"
      className="relative flex h-7 w-7 items-center justify-center rounded-lg bg-brand"
    >
      <span className="absolute left-1.5 right-1.5 top-1/2 h-px bg-on-brand/40" />
      <span className="relative h-2.5 w-2.5 rounded-full bg-on-brand" />
    </span>
  );
}

export function PublicNavbar() {
  const [scrollY, setScrollY] = useState(0);
  const [mobileOpen, setMobileOpen] = useState(false);
  const pathname = useRouterState({ select: (s) => s.location.pathname });
  const auth = useAuth();

  useEffect(() => {
    const onScroll = () => setScrollY(window.scrollY);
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

  const scrolled = scrollY > 12;
  const linkBase =
    "rounded py-1 text-[14px] transition-colors duration-150 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand";
  const primary =
    "bg-brand text-on-brand hover:bg-brand-hover focus-visible:ring-brand focus-visible:ring-offset-page";

  return (
    <header
      className={cn(
        "sticky top-0 z-40 border-b transition-colors duration-200",
        scrolled || mobileOpen
          ? "border-line bg-page/90 backdrop-blur-md"
          : "border-transparent bg-page/0",
      )}
    >
      <div className="mx-auto flex h-16 max-w-[1240px] items-center justify-between px-4 font-geist sm:px-6 lg:px-8">
        <Link
          to="/"
          className="inline-flex items-center gap-2.5 rounded-md text-ink focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand"
        >
          <RelayAIMark />
          <span className="text-[17px] font-semibold tracking-[-0.02em]">RelayAI</span>
        </Link>

        <nav aria-label="Main navigation" className="hidden items-center gap-7 lg:flex">
          {NAV_ITEMS.map((item) => {
            const active =
              item.matchPrefix &&
              (pathname === item.matchPrefix || pathname.startsWith(item.matchPrefix + "/"));
            const tone = active ? "font-medium text-ink" : "text-ink-muted hover:text-ink";
            return item.to ? (
              <Link key={item.label} to={item.to} className={cn(linkBase, tone)}>
                {item.label}
              </Link>
            ) : (
              <a key={item.label} href={item.href} className={cn(linkBase, tone)}>
                {item.label}
              </a>
            );
          })}
        </nav>

        <div className="hidden items-center gap-2 lg:flex">
          <ThemeToggle />
          {auth.token ? (
            <Link
              to="/dashboard"
              className={cn(
                "inline-flex min-h-10 items-center gap-1.5 rounded-lg px-4 text-[14px] font-medium transition-colors duration-150 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-offset-2",
                primary,
              )}
            >
              Open dashboard
              <ArrowRight className="h-3.5 w-3.5" />
            </Link>
          ) : (
            <>
              <Link
                to="/login"
                className="rounded-md px-3 py-2 text-[14px] font-medium text-ink-muted transition-colors duration-150 hover:text-ink focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand"
              >
                Sign in
              </Link>
              <Link
                to="/signup"
                className={cn(
                  "inline-flex min-h-10 items-center gap-1.5 rounded-lg px-4 text-[14px] font-medium transition-colors duration-150 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-offset-2",
                  primary,
                )}
              >
                Get started
                <ArrowRight className="h-3.5 w-3.5" />
              </Link>
            </>
          )}
        </div>

        <div className="flex items-center gap-2 lg:hidden">
          <ThemeToggle className="h-11 w-11" />
          <button
            type="button"
            onClick={() => setMobileOpen((v) => !v)}
            aria-expanded={mobileOpen}
            aria-controls="public-mobile-menu"
            aria-label={mobileOpen ? "Close navigation menu" : "Open navigation menu"}
            className="inline-flex h-11 w-11 items-center justify-center rounded-lg border border-line text-ink focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand"
          >
            {mobileOpen ? <X className="h-5 w-5" /> : <Menu className="h-5 w-5" />}
          </button>
        </div>
      </div>

      {mobileOpen && (
        <div
          id="public-mobile-menu"
          className="flex h-[calc(100dvh-4rem)] flex-col overflow-y-auto border-t border-line bg-page px-4 pb-6 pt-2 font-geist lg:hidden"
        >
          <nav aria-label="Mobile navigation" className="flex flex-col">
            {NAV_ITEMS.map((item) => {
              const cls =
                "border-b border-line py-4 text-[20px] font-medium tracking-[-0.01em] text-ink";
              return item.to ? (
                <Link
                  key={item.label}
                  to={item.to}
                  onClick={() => setMobileOpen(false)}
                  className={cls}
                >
                  {item.label}
                </Link>
              ) : (
                <a
                  key={item.label}
                  href={item.href}
                  onClick={() => setMobileOpen(false)}
                  className={cls}
                >
                  {item.label}
                </a>
              );
            })}
          </nav>
          <div className="mt-auto flex flex-col gap-3 pt-6">
            {auth.token ? (
              <Link
                to="/dashboard"
                onClick={() => setMobileOpen(false)}
                className="inline-flex min-h-12 items-center justify-center gap-1.5 rounded-lg bg-brand text-[16px] font-medium text-ink"
              >
                Open dashboard
                <ArrowRight className="h-4 w-4" />
              </Link>
            ) : (
              <>
                <Link
                  to="/signup"
                  onClick={() => setMobileOpen(false)}
                  className="inline-flex min-h-12 items-center justify-center gap-1.5 rounded-lg bg-brand text-[16px] font-medium text-ink"
                >
                  Get started
                  <ArrowRight className="h-4 w-4" />
                </Link>
                <Link
                  to="/login"
                  onClick={() => setMobileOpen(false)}
                  className="inline-flex min-h-12 items-center justify-center rounded-lg border border-line bg-raised text-[16px] font-medium text-ink"
                >
                  Sign in
                </Link>
              </>
            )}
          </div>
        </div>
      )}
    </header>
  );
}
