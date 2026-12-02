import { Link, useRouterState } from "@tanstack/react-router";
import { cn } from "@/lib/utils";
import { developerNav, PORTAL_BRAND } from "../../navigation/developer-navigation";

export function DeveloperSidebar() {
  const path = useRouterState({ select: (r) => r.location.pathname });
  const { Icon } = PORTAL_BRAND;

  return (
    <aside className="hidden md:flex w-60 shrink-0 flex-col border-r border-sidebar-border bg-sidebar text-sidebar-foreground">
      <div className="flex h-14 items-center gap-2 px-5 border-b border-sidebar-border">
        <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-primary/15 text-primary">
          <Icon className="h-4 w-4" />
        </div>
        <div className="leading-tight">
          <div className="text-sm font-semibold">{PORTAL_BRAND.name}</div>
          <div className="text-[10px] uppercase tracking-wider text-muted-foreground">{PORTAL_BRAND.subtitle}</div>
        </div>
      </div>

      <nav className="flex-1 px-3 py-4 space-y-1">
        {developerNav.map((item) => {
          const active = "exact" in item && item.exact
            ? path === item.to
            : path === item.to || path.startsWith(item.to + "/");
          const NavIcon = item.icon;
          return (
            <Link
              key={item.to}
              to={item.to}
              className={cn(
                "group relative flex items-center gap-3 rounded-md px-3 py-2 text-sm transition-colors",
                active
                  ? "bg-sidebar-accent text-sidebar-accent-foreground"
                  : "text-muted-foreground hover:text-sidebar-foreground hover:bg-sidebar-accent/60",
              )}
            >
              {active && <span className="absolute left-0 top-1.5 bottom-1.5 w-0.5 rounded-r bg-primary" />}
              <NavIcon className="h-4 w-4" />
              <span>{item.label}</span>
            </Link>
          );
        })}
      </nav>
    </aside>
  );
}
