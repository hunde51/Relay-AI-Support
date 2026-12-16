import { createFileRoute, Outlet, redirect, useRouterState } from "@tanstack/react-router";
import { AdminAppShell } from "@/dashboards/admin/components/layout/AdminAppShell";

const PUBLIC_PATHS = ["/platform-admin/login", "/platform-admin/accept"];

export const Route = createFileRoute("/platform-admin")({
  beforeLoad: ({ location }) => {
    // Only run this guard in the browser — localStorage doesn't exist on the server
    if (typeof window === "undefined") return;

    // Doc 20: sign-in and invitation acceptance are reachable without a session.
    if (PUBLIC_PATHS.includes(location.pathname)) return;

    const token = localStorage.getItem("PLATFORM_ADMIN_TOKEN");
    if (!token) {
      throw redirect({ to: "/platform-admin/login" });
    }
  },
  component: PlatformAdminLayout,
});

function PlatformAdminLayout() {
  const pathname = useRouterState({ select: (s) => s.location.pathname });
  if (PUBLIC_PATHS.includes(pathname)) {
    return <Outlet />;
  }

  return (
    <AdminAppShell>
      <Outlet />
    </AdminAppShell>
  );
}
