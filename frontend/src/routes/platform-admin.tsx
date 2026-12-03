import { createFileRoute, Outlet, redirect, useRouterState } from "@tanstack/react-router";
import { AdminAppShell } from "@/dashboards/admin/components/layout/AdminAppShell";

export const Route = createFileRoute("/platform-admin")({
  beforeLoad: ({ location }) => {
    if (typeof window === "undefined") return;
    const isLoginPage = location.pathname === "/platform-admin/login";
    if (isLoginPage) return; // let the login page render without a token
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

  // Login page renders bare — no sidebar, no shell
  if (isLoginPage) {
    return <Outlet />;
  }

  return (
    <AdminAppShell>
      <Outlet />
    </AdminAppShell>
  );
}
