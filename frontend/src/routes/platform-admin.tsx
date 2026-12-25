import { useEffect, useSyncExternalStore } from "react";
import {
  createFileRoute,
  Outlet,
  redirect,
  useNavigate,
  useRouterState,
} from "@tanstack/react-router";
import { Loader2 } from "lucide-react";
import { AdminAppShell } from "@/dashboards/admin/components/layout/AdminAppShell";

const PUBLIC_PATHS = ["/platform-admin/login", "/platform-admin/accept"];
const TOKEN_KEY = "PLATFORM_ADMIN_TOKEN";

export const Route = createFileRoute("/platform-admin")({
  // Fast path for in-app navigation. First loads (SSR) and sessions ending
  // while a page is open are handled by the layout below; the API rejects
  // requests without a valid platform-admin session regardless.
  beforeLoad: ({ location }) => {
    if (typeof window === "undefined") return;
    // Doc 20: sign-in and invitation acceptance are reachable without a session.
    if (PUBLIC_PATHS.includes(location.pathname)) return;
    if (!localStorage.getItem(TOKEN_KEY)) {
      throw redirect({ to: "/platform-admin/login", replace: true });
    }
  },
  component: PlatformAdminLayout,
});

function subscribe(onChange: () => void) {
  // Fires when another tab signs in or out.
  window.addEventListener("storage", onChange);
  return () => window.removeEventListener("storage", onChange);
}

/** The stored admin token; ``undefined`` on the server, where it cannot be known. */
function useAdminToken(): string | null | undefined {
  return useSyncExternalStore(
    subscribe,
    () => localStorage.getItem(TOKEN_KEY),
    () => undefined,
  );
}

function PlatformAdminLayout() {
  const pathname = useRouterState({ select: (s) => s.location.pathname });
  const navigate = useNavigate();
  const token = useAdminToken();
  const isPublic = PUBLIC_PATHS.includes(pathname);

  useEffect(() => {
    if (!isPublic && token === null) navigate({ to: "/platform-admin/login", replace: true });
  }, [isPublic, token, navigate]);

  if (isPublic) return <Outlet />;
  if (!token) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-background">
        <Loader2 className="h-7 w-7 animate-spin text-primary" aria-label="Loading" />
      </div>
    );
  }
  return (
    <AdminAppShell>
      <Outlet />
    </AdminAppShell>
  );
}
