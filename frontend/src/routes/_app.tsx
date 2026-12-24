import { createFileRoute, Outlet } from "@tanstack/react-router";
import { DeveloperAppShell } from "@/dashboards/developer/components/layout/DeveloperAppShell";
import { OrganizationStatusBanner } from "@/components/OrganizationStatusBanner";
import { RequireVerifiedEmail } from "@/components/RequireVerifiedEmail";

export const Route = createFileRoute("/_app")({
  component: AppLayout,
});

function AppLayout() {
  return (
    <RequireVerifiedEmail>
      <DeveloperAppShell>
        <OrganizationStatusBanner />
        <Outlet />
      </DeveloperAppShell>
    </RequireVerifiedEmail>
  );
}
