import { Bell, Search, ChevronDown, Menu } from "lucide-react";
import { useNavigate } from "@tanstack/react-router";
import { useAuth } from "@/lib/auth";
import { useCurrentUser } from "@/lib/queries";

interface DeveloperTopbarProps {
  onOpenCommand: () => void;
  onToggleMobileNav: () => void;
}

export function DeveloperTopbar({ onOpenCommand, onToggleMobileNav }: DeveloperTopbarProps) {
  const auth = useAuth();
  const navigate = useNavigate();
  const { data: me } = useCurrentUser(auth.userId);
  const displayName = me?.name ?? "Signed in";
  const initials =
    displayName
      .split(/\s+/)
      .map((part) => part[0])
      .join("")
      .slice(0, 2)
      .toUpperCase() || "RL";

  return (
    <header className="flex h-14 items-center justify-between gap-3 border-b border-border bg-background/80 px-3 backdrop-blur-md md:px-6 sticky top-0 z-30">
      <button
        onClick={onToggleMobileNav}
        className="md:hidden flex h-9 w-9 items-center justify-center rounded-lg text-muted-foreground hover:bg-card hover:text-foreground -ml-1"
        aria-label="Toggle navigation"
      >
        <Menu className="h-4 w-4" />
      </button>

      <button
        onClick={onOpenCommand}
        className="group flex flex-1 max-w-md items-center gap-2 rounded-lg border border-border bg-card/60 px-3 py-2 text-sm text-muted-foreground transition-colors hover:bg-card hover:text-foreground min-w-0"
      >
        <Search className="h-4 w-4 shrink-0" />
        <span className="flex-1 text-left truncate">Search…</span>
        <kbd className="hidden sm:inline-flex items-center gap-1 rounded border border-border bg-muted/60 px-1.5 py-0.5 text-[10px] font-mono text-muted-foreground shrink-0">
          ⌘K
        </kbd>
      </button>

      <div className="flex items-center gap-1 md:gap-2 shrink-0">
        <button className="relative flex h-9 w-9 items-center justify-center rounded-lg text-muted-foreground transition-colors hover:bg-card hover:text-foreground">
          <Bell className="h-4 w-4" />
          <span className="absolute right-2 top-2 h-1.5 w-1.5 rounded-full bg-primary" />
        </button>
        {auth.token ? (
          <>
            <div
              className="flex items-center gap-1.5 rounded-lg pl-1 pr-1.5 md:pr-2 py-1"
              title={me ? `${me.email} · ${me.organization_name}` : ""}
            >
              <div className="flex h-7 w-7 items-center justify-center rounded-full bg-gradient-to-br from-primary/40 to-info/40 text-xs font-medium text-foreground">
                {initials}
              </div>
              <span className="hidden sm:flex flex-col leading-tight max-w-[160px]">
                <span className="text-sm truncate">{displayName}</span>
                {me?.organization_name && (
                  <span className="text-[11px] text-muted-foreground truncate">
                    {me.organization_name}
                  </span>
                )}
              </span>
              <ChevronDown className="hidden sm:block h-3.5 w-3.5 text-muted-foreground shrink-0" />
            </div>
            <button
              onClick={() => {
                auth.logout();
                navigate({ to: "/login", replace: true });
              }}
              className="rounded bg-red-600 px-2 md:px-3 py-1 text-white text-xs md:text-sm"
            >
              Logout
            </button>
          </>
        ) : null}
      </div>
    </header>
  );
}
