import { createFileRoute, Outlet, redirect } from "@tanstack/react-router";
import { PlatformAdminShell } from "@/components/platform-admin/PlatformAdminShell";

export const Route = createFileRoute("/_platform-admin")({
  beforeLoad: () => {
    if (typeof window === "undefined") return;
    const token = localStorage.getItem("PLATFORM_ADMIN_TOKEN");
    const path = window.location.pathname;
    if (!token && !path.startsWith("/platform-admin/login")) {
      throw redirect({ to: "/platform-admin/login" });
    }
  },
  component: PlatformAdminLayout,
});

function PlatformAdminLayout() {
  return (
    <PlatformAdminShell>
      <Outlet />
    </PlatformAdminShell>
  );
}
