import { createFileRoute, Outlet } from "@tanstack/react-router";
import { DeveloperAppShell } from "@/dashboards/developer/components/layout/DeveloperAppShell";

export const Route = createFileRoute("/_app")({
  component: AppLayout,
});

function AppLayout() {
  return (
    <DeveloperAppShell>
      <Outlet />
    </DeveloperAppShell>
  );
}
