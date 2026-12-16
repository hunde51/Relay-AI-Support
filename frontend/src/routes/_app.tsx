import { createFileRoute, Outlet } from "@tanstack/react-router";
import { DeveloperAppShell } from "@/dashboards/developer/components/layout/DeveloperAppShell";
import { OrganizationStatusBanner } from "@/components/OrganizationStatusBanner";

export const Route = createFileRoute("/_app")({
  component: AppLayout,
});

function AppLayout() {
  return (
    <DeveloperAppShell>
      <OrganizationStatusBanner />
      <Outlet />
    </DeveloperAppShell>
  );
}
