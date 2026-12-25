import { Link, useRouterState } from "@tanstack/react-router";
import { cn } from "@/lib/utils";
import { useUsageLimits } from "@/lib/queries";
import { developerNav, PORTAL_BRAND } from "../../navigation/developer-navigation";

export function SidebarBrand() {
  const { Icon } = PORTAL_BRAND;
  return (
    <div className="flex h-14 shrink-0 items-center gap-2.5 border-b border-sidebar-border px-4">
      <div className="flex h-7 w-7 items-center justify-center rounded-md bg-primary text-primary-foreground">
        <Icon className="h-3.5 w-3.5" aria-hidden="true" />
      </div>
      <div className="leading-tight">
        <div className="text-sm font-semibold">{PORTAL_BRAND.name}</div>
        <div className="text-[11px] text-muted-foreground">{PORTAL_BRAND.subtitle}</div>
      </div>
    </div>
  );
}

export function SidebarNav({ onNavigate }: { onNavigate?: () => void }) {
  const path = useRouterState({ select: (r) => r.location.pathname });
  return (
    <nav aria-label="Portal" className="flex-1 space-y-0.5 overflow-y-auto px-2 py-3">
      {developerNav.map((item) => {
        const active =
          "exact" in item && item.exact
            ? path === item.to
            : path === item.to || path.startsWith(item.to + "/");
        const NavIcon = item.icon;
        return (
          <Link
            key={item.to}
            to={item.to}
            onClick={onNavigate}
            aria-current={active ? "page" : undefined}
            className={cn(
              "relative flex items-center gap-2.5 rounded-md px-2.5 py-2 text-sm transition-colors",
              active
                ? "bg-sidebar-accent font-medium text-sidebar-accent-foreground"
                : "text-muted-foreground hover:bg-sidebar-accent/60 hover:text-sidebar-foreground",
            )}
          >
            {active && (
              <span
                className="absolute inset-y-1.5 left-0 w-0.5 rounded-r bg-primary"
                aria-hidden="true"
              />
            )}
            <NavIcon className="h-4 w-4 shrink-0" aria-hidden="true" />
            <span>{item.label}</span>
          </Link>
        );
      })}
    </nav>
  );
}

function titleCase(s: string) {
  return s.charAt(0).toUpperCase() + s.slice(1);
}

/** Plan name and this month's API requests against the plan's quota. */
export function SidebarPlan({ onNavigate }: { onNavigate?: () => void }) {
  const { data } = useUsageLimits();
  if (!data) return <div className="h-[88px] border-t border-sidebar-border" aria-hidden="true" />;
  const used = data.usage.api_requests ?? 0;
  const limit = data.limits.monthly_api_request_limit;
  const pct = limit ? Math.min(100, (used / limit) * 100) : 0;
  return (
    <div className="border-t border-sidebar-border p-3">
      <div className="rounded-md border border-sidebar-border bg-card px-3 py-2.5">
        <div className="flex items-center justify-between text-xs">
          <span className="font-medium">{titleCase(data.plan)} plan</span>
          <Link
            to="/usage"
            onClick={onNavigate}
            className="text-muted-foreground hover:text-foreground"
          >
            Usage
          </Link>
        </div>
        <div className="mt-2 flex items-baseline justify-between text-[11px] text-muted-foreground">
          <span>API requests this month</span>
          <span className="tabular-nums text-foreground">
            {used.toLocaleString()}
            <span className="text-muted-foreground">
              {" "}
              / {limit === null ? "∞" : limit.toLocaleString()}
            </span>
          </span>
        </div>
        {limit !== null && (
          <div
            className="mt-1.5 h-1 overflow-hidden rounded-full bg-muted"
            role="progressbar"
            aria-label="API requests this month"
            aria-valuemin={0}
            aria-valuemax={limit}
            aria-valuenow={used}
          >
            <div className="h-full rounded-full bg-foreground/70" style={{ width: `${pct}%` }} />
          </div>
        )}
      </div>
    </div>
  );
}
