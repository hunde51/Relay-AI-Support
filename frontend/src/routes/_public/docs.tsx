import { createFileRoute, Outlet } from "@tanstack/react-router";
import { DocsShell } from "@/dashboards/public/docs/components/DocsShell";

export const Route = createFileRoute("/_public/docs")({
  component: DocsLayout,
});

function DocsLayout() {
  return (
    <DocsShell>
      <Outlet />
    </DocsShell>
  );
}
