import { createFileRoute, Outlet, redirect } from "@tanstack/react-router";
import { AdminAppShell } from "@/dashboards/admin/components/layout/AdminAppShell";

export const Route = createFileRoute("/platform-admin")({
  beforeLoad: ({ location }) => {
    if (typeof window === "undefined") return;
    const token = localStorage.getItem("PLATFORM_ADMIN_TOKEN");
    if (!token && location.pathname !== "/platform-admin/login") {
      throw redirect({ to: "/platform-admin/login" });
    }
  },
  component: PlatformAdminLayout,
});

function PlatformAdminLayout() {
  return (
    <AdminAppShell>
      <Outlet />
    </AdminAppShell>
  );
}
