import { Link, useRouterState } from "@tanstack/react-router";
import { X } from "lucide-react";
import { cn } from "@/lib/utils";
import { Sheet, SheetContent } from "@/components/ui/sheet";
import { useAuth } from "@/lib/auth";
import { useCurrentUser } from "@/lib/queries";
import { developerNav, PORTAL_BRAND } from "../../navigation/developer-navigation";

export function DeveloperMobileSidebar({
  open,
  onOpenChange,
}: {
  open: boolean;
  onOpenChange: (v: boolean) => void;
}) {
  const path = useRouterState({ select: (r) => r.location.pathname });
  const auth = useAuth();
  const { data: me } = useCurrentUser(auth.userId);
  const { Icon } = PORTAL_BRAND;
  const displayName = me?.name ?? "Signed in";
  const initials =
    displayName
      .split(/\s+/)
      .map((part) => part[0])
      .join("")
      .slice(0, 2)
      .toUpperCase() || "RL";

  return (
    <Sheet open={open} onOpenChange={onOpenChange}>
      <SheetContent
        side="left"
        className="p-0 w-64 flex flex-col bg-sidebar text-sidebar-foreground border-r-sidebar-border"
      >
        <div className="flex h-14 items-center gap-2 px-5 border-b border-sidebar-border shrink-0">
          <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-primary/15 text-primary">
            <Icon className="h-4 w-4" />
          </div>
          <div className="leading-tight">
            <div className="text-sm font-semibold">{PORTAL_BRAND.name}</div>
            <div className="text-[10px] uppercase tracking-wider text-muted-foreground">
              {PORTAL_BRAND.subtitle}
            </div>
          </div>
        </div>

        <nav className="flex-1 px-3 py-4 space-y-1 overflow-y-auto">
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
                onClick={() => onOpenChange(false)}
                className={cn(
                  "group relative flex items-center gap-3 rounded-md px-3 py-2.5 text-sm transition-colors",
                  active
                    ? "bg-sidebar-accent text-sidebar-accent-foreground"
                    : "text-muted-foreground hover:text-sidebar-foreground hover:bg-sidebar-accent/60",
                )}
              >
                {active && (
                  <span className="absolute left-0 top-1.5 bottom-1.5 w-0.5 rounded-r bg-primary" />
                )}
                <NavIcon className="h-4 w-4" />
                <span>{item.label}</span>
              </Link>
            );
          })}
        </nav>

        {auth.token && (
          <div className="border-t border-sidebar-border p-3">
            <div className="flex items-center gap-3 px-2 py-1.5">
              <div className="flex h-8 w-8 items-center justify-center rounded-full bg-gradient-to-br from-primary/40 to-info/40 text-xs font-medium text-foreground shrink-0">
                {initials}
              </div>
              <div className="min-w-0">
                <div className="text-sm truncate">{displayName}</div>
                <div className="text-xs text-muted-foreground truncate">
                  {me?.organization_name ?? ""}
                </div>
              </div>
            </div>
          </div>
        )}
      </SheetContent>
    </Sheet>
  );
}
