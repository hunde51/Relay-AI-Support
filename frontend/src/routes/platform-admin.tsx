import { createFileRoute, Outlet, redirect } from "@tanstack/react-router";
import { PlatformAdminShell } from "@/components/platform-admin/PlatformAdminShell";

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
    <PlatformAdminShell>
      <Outlet />
    </PlatformAdminShell>
  );
}
