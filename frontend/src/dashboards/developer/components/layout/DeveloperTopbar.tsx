import { Bell, ChevronDown, LogOut, Menu, Search, Settings, Users } from "lucide-react";
import { Link, useNavigate } from "@tanstack/react-router";
import { formatDistanceToNow } from "date-fns";
import { useAuth } from "@/lib/auth";
import { useCurrentUser, useMarkNotificationRead, useNotifications } from "@/lib/queries";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";

interface DeveloperTopbarProps {
  onOpenCommand: () => void;
  onToggleMobileNav: () => void;
}

const ROLE_LABELS: Record<string, string> = {
  admin: "Admin",
  developer: "Developer",
  viewer: "Viewer",
};

function initialsOf(name: string) {
  return (
    name
      .split(/\s+/)
      .map((part) => part[0])
      .join("")
      .slice(0, 2)
      .toUpperCase() || "RL"
  );
}

function utcDate(iso: string): Date {
  return new Date(/([zZ]|[+-]\d\d:\d\d)$/.test(iso) ? iso : `${iso}Z`);
}

function NotificationsMenu({ userId }: { userId: string | null }) {
  const { data: items = [] } = useNotifications(userId);
  const markRead = useMarkNotificationRead();
  const unread = items.filter((n) => !n.read_at).length;
  return (
    <Popover>
      <PopoverTrigger
        className="relative flex h-8 w-8 items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-accent hover:text-foreground"
        aria-label={unread ? `Notifications, ${unread} unread` : "Notifications"}
      >
        <Bell className="h-4 w-4" aria-hidden="true" />
        {unread > 0 && (
          <span
            className="absolute right-1.5 top-1.5 h-1.5 w-1.5 rounded-full bg-primary"
            aria-hidden="true"
          />
        )}
      </PopoverTrigger>
      <PopoverContent align="end" className="w-80 p-0">
        <div className="flex items-center justify-between border-b border-border px-3 py-2">
          <span className="text-sm font-medium">Notifications</span>
          {unread > 0 && <span className="text-xs text-muted-foreground">{unread} unread</span>}
        </div>
        {items.length === 0 ? (
          <p className="px-3 py-6 text-center text-sm text-muted-foreground">
            You're all caught up.
          </p>
        ) : (
          <ul className="max-h-80 divide-y divide-border overflow-y-auto">
            {items.slice(0, 20).map((n) => (
              <li key={n.id}>
                <button
                  type="button"
                  onClick={() => !n.read_at && markRead.mutate(n.id)}
                  className="w-full px-3 py-2.5 text-left hover:bg-accent"
                >
                  <div className="flex items-start gap-2">
                    <span
                      className={`mt-1.5 h-1.5 w-1.5 shrink-0 rounded-full ${n.read_at ? "bg-transparent" : "bg-primary"}`}
                      aria-hidden="true"
                    />
                    <div className="min-w-0 flex-1">
                      <div className="truncate text-sm">{n.title}</div>
                      {n.body && (
                        <div className="line-clamp-2 text-xs text-muted-foreground">{n.body}</div>
                      )}
                      <div className="mt-0.5 text-[11px] text-muted-foreground">
                        {formatDistanceToNow(utcDate(n.created_at), { addSuffix: true })}
                        {!n.read_at && <span className="sr-only"> (unread)</span>}
                      </div>
                    </div>
                  </div>
                </button>
              </li>
            ))}
          </ul>
        )}
      </PopoverContent>
    </Popover>
  );
}

export function DeveloperTopbar({ onOpenCommand, onToggleMobileNav }: DeveloperTopbarProps) {
  const auth = useAuth();
  const navigate = useNavigate();
  const { data: me } = useCurrentUser(auth.userId);
  const displayName = me?.name ?? "Signed in";

  return (
    <header className="sticky top-0 z-30 flex h-14 items-center gap-3 border-b border-border bg-background px-3 md:px-4 xl:px-5">
      <button
        onClick={onToggleMobileNav}
        className="-ml-1 flex h-8 w-8 items-center justify-center rounded-md text-muted-foreground hover:bg-accent hover:text-foreground md:hidden"
        aria-label="Open navigation"
      >
        <Menu className="h-4 w-4" />
      </button>

      <button
        onClick={onOpenCommand}
        className="flex h-8 min-w-0 max-w-sm flex-1 items-center gap-2 rounded-md border border-border bg-card px-2.5 text-sm text-muted-foreground transition-colors hover:border-input hover:text-foreground"
      >
        <Search className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
        <span className="flex-1 truncate text-left">Search</span>
        <kbd className="hidden shrink-0 rounded border border-border px-1.5 font-mono text-[10px] sm:inline">
          ⌘K
        </kbd>
      </button>

      <div className="ml-auto flex shrink-0 items-center gap-1">
        {auth.token && (
          <>
            <NotificationsMenu userId={auth.userId} />
            <DropdownMenu>
              <DropdownMenuTrigger className="flex items-center gap-2 rounded-md py-1 pl-1 pr-1.5 hover:bg-accent md:pr-2">
                <span className="flex h-7 w-7 items-center justify-center rounded-full bg-muted text-[11px] font-medium">
                  {initialsOf(displayName)}
                </span>
                <span className="hidden max-w-[180px] flex-col text-left leading-tight sm:flex">
                  <span className="truncate text-sm">{displayName}</span>
                  {me?.organization_name && (
                    <span className="truncate text-[11px] text-muted-foreground">
                      {me.organization_name}
                    </span>
                  )}
                </span>
                <ChevronDown
                  className="hidden h-3.5 w-3.5 shrink-0 text-muted-foreground sm:block"
                  aria-hidden="true"
                />
                <span className="sr-only">Account menu</span>
              </DropdownMenuTrigger>
              <DropdownMenuContent align="end" className="w-60">
                <DropdownMenuLabel className="font-normal">
                  <div className="truncate text-sm font-medium">{displayName}</div>
                  {me && <div className="truncate text-xs text-muted-foreground">{me.email}</div>}
                  {me && (
                    <div className="mt-1 truncate text-xs text-muted-foreground">
                      {me.organization_name} · {ROLE_LABELS[me.role] ?? me.role}
                    </div>
                  )}
                </DropdownMenuLabel>
                <DropdownMenuSeparator />
                <DropdownMenuItem asChild>
                  <Link to="/settings">
                    <Settings className="mr-2 h-4 w-4" aria-hidden="true" /> Settings
                  </Link>
                </DropdownMenuItem>
                <DropdownMenuItem asChild>
                  <Link to="/team">
                    <Users className="mr-2 h-4 w-4" aria-hidden="true" /> Team
                  </Link>
                </DropdownMenuItem>
                <DropdownMenuSeparator />
                <DropdownMenuItem
                  onSelect={() => {
                    auth.logout();
                    navigate({ to: "/login", replace: true });
                  }}
                >
                  <LogOut className="mr-2 h-4 w-4" aria-hidden="true" /> Sign out
                </DropdownMenuItem>
              </DropdownMenuContent>
            </DropdownMenu>
          </>
        )}
      </div>
    </header>
  );
}
