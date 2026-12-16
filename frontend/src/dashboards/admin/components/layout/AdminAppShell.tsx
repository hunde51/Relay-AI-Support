import { type ReactNode, useState } from "react";
import { Link, useNavigate, useRouterState } from "@tanstack/react-router";
import { Shield, LogOut, Menu, X } from "lucide-react";
import { cn } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { adminApi, clearAdminSession } from "@/lib/api/adminClient";
import { adminNav } from "../../navigation/admin-navigation";
import { usePlatformMe } from "../../hooks/usePlatformMe";
import { ReauthProvider } from "../ReauthDialog";

function NavItems({ onNavigate }: { onNavigate?: () => void }) {
  const path = useRouterState({ select: (r) => r.location.pathname });
  const { data: me } = usePlatformMe();

  return (
    <>
      {adminNav
        .filter(
          (item) => !("permission" in item) || Boolean(me?.permissions.includes(item.permission)),
        )
        .map((item) => {
          const active =
            "exact" in item && item.exact ? path === item.to : path.startsWith(item.to);
          const Icon = item.icon;
          return (
            <Link
              key={item.to}
              to={item.to}
              onClick={onNavigate}
              className={cn(
                "group relative flex items-center gap-3 rounded-md px-3 py-2 text-sm transition-colors",
                active
                  ? "bg-sidebar-accent text-sidebar-accent-foreground"
                  : "text-muted-foreground hover:text-sidebar-foreground hover:bg-sidebar-accent/60",
              )}
            >
              {active && (
                <span className="absolute left-0 top-1.5 bottom-1.5 w-0.5 rounded-r bg-destructive" />
              )}
              <Icon className="h-4 w-4" />
              <span>{item.label}</span>
            </Link>
          );
        })}
    </>
  );
}

export function AdminAppShell({ children }: { children: ReactNode }) {
  const navigate = useNavigate();
  const [mobileOpen, setMobileOpen] = useState(false);
  const adminName =
    typeof window !== "undefined"
      ? (localStorage.getItem("PLATFORM_ADMIN_NAME") ?? "Operator")
      : "Operator";

  async function logout() {
    // Doc 20: ends every session of this admin on the server (token_version bump).
    try {
      await adminApi.logout();
    } catch {
      // the local session is cleared anyway
    }
    clearAdminSession();
    navigate({ to: "/platform-admin/login" });
  }

  return (
    <div className="flex min-h-screen bg-background">
      {/* Desktop sidebar */}
      <aside className="hidden md:flex w-60 shrink-0 flex-col border-r border-sidebar-border bg-sidebar text-sidebar-foreground">
        <div className="flex h-14 items-center gap-2 px-5 border-b border-sidebar-border">
          <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-destructive/15 text-destructive">
            <Shield className="h-4 w-4" />
          </div>
          <div className="leading-tight">
            <div className="text-sm font-semibold">RelayAI</div>
            <div className="text-[10px] uppercase tracking-wider text-destructive font-medium">
              Platform Admin
            </div>
          </div>
        </div>
        <nav className="flex-1 px-3 py-4 space-y-1">
          <NavItems />
        </nav>
        <div className="p-3 border-t border-sidebar-border space-y-2">
          <div className="flex items-center gap-2 px-2 py-1">
            <div className="flex h-7 w-7 items-center justify-center rounded-full bg-destructive/15 text-destructive text-xs font-medium">
              {adminName.slice(0, 2).toUpperCase()}
            </div>
            <span className="text-xs text-muted-foreground truncate">{adminName}</span>
          </div>
          <Button
            variant="ghost"
            size="sm"
            className="w-full justify-start text-xs text-muted-foreground"
            onClick={logout}
          >
            <LogOut className="h-3.5 w-3.5 mr-2" />
            Sign out
          </Button>
        </div>
      </aside>

      {/* Mobile header */}
      <div className="flex flex-col flex-1 min-w-0">
        <header className="md:hidden flex items-center gap-3 h-14 px-4 border-b border-border bg-background">
          <button onClick={() => setMobileOpen(true)} className="p-1 rounded hover:bg-accent">
            <Menu className="h-5 w-5" />
          </button>
          <div className="flex items-center gap-2">
            <Shield className="h-4 w-4 text-destructive" />
            <span className="text-sm font-semibold">Platform Admin</span>
          </div>
        </header>

        {/* Mobile overlay */}
        {mobileOpen && (
          <div className="fixed inset-0 z-50 flex md:hidden">
            <div className="w-64 flex flex-col bg-sidebar text-sidebar-foreground border-r border-sidebar-border">
              <div className="flex h-14 items-center justify-between px-5 border-b border-sidebar-border">
                <div className="flex items-center gap-2">
                  <Shield className="h-4 w-4 text-destructive" />
                  <span className="text-sm font-semibold text-destructive">Platform Admin</span>
                </div>
                <button onClick={() => setMobileOpen(false)}>
                  <X className="h-4 w-4" />
                </button>
              </div>
              <nav className="flex-1 px-3 py-4 space-y-1">
                <NavItems onNavigate={() => setMobileOpen(false)} />
              </nav>
              <div className="p-3 border-t border-sidebar-border">
                <Button
                  variant="ghost"
                  size="sm"
                  className="w-full justify-start text-xs text-muted-foreground"
                  onClick={logout}
                >
                  <LogOut className="h-3.5 w-3.5 mr-2" />
                  Sign out
                </Button>
              </div>
            </div>
            <div className="flex-1 bg-black/50" onClick={() => setMobileOpen(false)} />
          </div>
        )}

        <main className="flex-1 overflow-auto">
          <ReauthProvider>{children}</ReauthProvider>
        </main>
      </div>
    </div>
  );
}
