import { createFileRoute, Outlet, redirect, useRouterState } from "@tanstack/react-router";
import { AdminAppShell } from "@/dashboards/admin/components/layout/AdminAppShell";

export const Route = createFileRoute("/platform-admin")({
  beforeLoad: ({ location }) => {
    // Only run this guard in the browser — localStorage doesn't exist on the server
    if (typeof window === "undefined") return;

    const isLoginPage = location.pathname === "/platform-admin/login";
    if (isLoginPage) return;

    const token = localStorage.getItem("PLATFORM_ADMIN_TOKEN");
    if (!token) {
      throw redirect({ to: "/platform-admin/login" });
    }
  },
  component: PlatformAdminLayout,
});

function PlatformAdminLayout() {
  const pathname = useRouterState({ select: (s) => s.location.pathname });
  const isLoginPage = pathname === "/platform-admin/login";

  if (isLoginPage) {
    return <Outlet />;
  }

  return (
    <AdminAppShell>
      <Outlet />
    </AdminAppShell>
  );
}
