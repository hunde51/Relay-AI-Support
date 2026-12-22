import { useEffect, useState } from "react";
import { Link, useRouterState } from "@tanstack/react-router";
import { Menu, X, ArrowRight } from "lucide-react";
import { useAuth } from "@/lib/auth";
import { cn } from "@/lib/utils";

const NAV_ITEMS = [
  { label: "Product", href: "/#capabilities", matchPrefix: "" },
  { label: "How it works", href: "/#how-it-works", matchPrefix: "" },
  { label: "Developers", href: "/#developers", matchPrefix: "" },
  { label: "Documentation", to: "/docs" as const, matchPrefix: "/docs" },
  { label: "Pricing", to: "/pricing" as const, matchPrefix: "/pricing" },
];

/** Scroll distance after which the landing page's dark hero is behind the bar. */
const HERO_SCROLL = 560;

/** RelayAI mark: a node on a line, the motif of the workflow diagrams. */
export function RelayAIMark({ dark }: { dark: boolean }) {
  return (
    <span
      aria-hidden="true"
      className={cn(
        "relative flex h-7 w-7 items-center justify-center rounded-lg",
        dark ? "bg-sage" : "bg-forest",
      )}
    >
      <span
        className={cn(
          "absolute left-1.5 right-1.5 top-1/2 h-px",
          dark ? "bg-forest/40" : "bg-sage/50",
        )}
      />
      <span className={cn("relative h-2.5 w-2.5 rounded-full", dark ? "bg-forest" : "bg-sage")} />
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

  const onLanding = pathname === "/";
  const dark = onLanding && scrollY < HERO_SCROLL && !mobileOpen;
  const scrolled = scrollY > 12;

  const linkBase =
    "rounded py-1 text-[14px] transition-colors duration-150 focus-visible:outline-none focus-visible:ring-2";
  const primary = dark
    ? "bg-sage text-forest hover:bg-[#C9E3C2] focus-visible:ring-sage focus-visible:ring-offset-forest"
    : "bg-moss text-ivory hover:bg-moss-dark focus-visible:ring-moss focus-visible:ring-offset-ivory";

  return (
    <header
      className={cn(
        "sticky top-0 z-40 border-b transition-colors duration-200",
        dark
          ? scrolled
            ? "border-night-rule bg-forest/90 backdrop-blur-md"
            : "border-transparent bg-transparent"
          : scrolled || mobileOpen
            ? "border-rule bg-ivory/95 backdrop-blur-md"
            : "border-transparent bg-ivory/85 backdrop-blur-sm",
      )}
    >
      <div className="mx-auto flex h-16 max-w-[1240px] items-center justify-between px-4 font-geist sm:px-6 lg:px-8">
        <Link
          to="/"
          className={cn(
            "inline-flex items-center gap-2.5 rounded-md focus-visible:outline-none focus-visible:ring-2",
            dark ? "text-ivory focus-visible:ring-sage" : "text-ink focus-visible:ring-moss",
          )}
        >
          <RelayAIMark dark={dark} />
          <span className="text-[17px] font-semibold tracking-[-0.02em]">RelayAI</span>
        </Link>

        <nav aria-label="Main navigation" className="hidden items-center gap-7 lg:flex">
          {NAV_ITEMS.map((item) => {
            const active =
              item.matchPrefix &&
              (pathname === item.matchPrefix || pathname.startsWith(item.matchPrefix + "/"));
            const tone = dark
              ? "text-night-mute hover:text-ivory focus-visible:ring-sage"
              : cn(
                  active ? "font-medium text-ink" : "text-mute hover:text-ink",
                  "focus-visible:ring-moss",
                );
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
                className={cn(
                  "rounded-md px-3 py-2 text-[14px] font-medium transition-colors duration-150 focus-visible:outline-none focus-visible:ring-2",
                  dark
                    ? "text-night-mute hover:text-ivory focus-visible:ring-sage"
                    : "text-mute hover:text-ink focus-visible:ring-moss",
                )}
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

        <button
          type="button"
          onClick={() => setMobileOpen((v) => !v)}
          aria-expanded={mobileOpen}
          aria-controls="public-mobile-menu"
          aria-label={mobileOpen ? "Close navigation menu" : "Open navigation menu"}
          className={cn(
            "inline-flex h-11 w-11 items-center justify-center rounded-lg border focus-visible:outline-none focus-visible:ring-2 lg:hidden",
            dark
              ? "border-night-rule text-ivory focus-visible:ring-sage"
              : "border-rule bg-paper text-ink focus-visible:ring-moss",
          )}
        >
          {mobileOpen ? <X className="h-5 w-5" /> : <Menu className="h-5 w-5" />}
        </button>
      </div>

      {mobileOpen && (
        <div
          id="public-mobile-menu"
          className="flex h-[calc(100dvh-4rem)] flex-col overflow-y-auto border-t border-rule bg-ivory px-4 pb-6 pt-2 font-geist lg:hidden"
        >
          <nav aria-label="Mobile navigation" className="flex flex-col">
            {NAV_ITEMS.map((item) => {
              const cls =
                "border-b border-rule py-4 text-[20px] font-medium tracking-[-0.01em] text-ink";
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
                className="inline-flex min-h-12 items-center justify-center gap-1.5 rounded-lg bg-moss text-[16px] font-medium text-ivory"
              >
                Open dashboard
                <ArrowRight className="h-4 w-4" />
              </Link>
            ) : (
              <>
                <Link
                  to="/signup"
                  onClick={() => setMobileOpen(false)}
                  className="inline-flex min-h-12 items-center justify-center gap-1.5 rounded-lg bg-moss text-[16px] font-medium text-ivory"
                >
                  Get started
                  <ArrowRight className="h-4 w-4" />
                </Link>
                <Link
                  to="/login"
                  onClick={() => setMobileOpen(false)}
                  className="inline-flex min-h-12 items-center justify-center rounded-lg border border-rule bg-paper text-[16px] font-medium text-ink"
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
