import { createFileRoute, Outlet, redirect } from "@tanstack/react-router";
import { DeveloperAppShell } from "@/dashboards/developer/components/layout/DeveloperAppShell";
import { OrganizationStatusBanner } from "@/components/OrganizationStatusBanner";
import { RequirePortalSession } from "@/components/RequirePortalSession";

export const Route = createFileRoute("/_app")({
  // Fast path for in-app navigation: no stored session, no portal route. The
  // component guard below covers first loads (SSR) and sessions that end while
  // a page is open; the API rejects unauthenticated requests regardless.
  beforeLoad: ({ location }) => {
    if (typeof window === "undefined") return;
    if (!localStorage.getItem("VITE_CURRENT_USER_TOKEN")) {
      throw redirect({ to: "/login", search: { redirect: location.href }, replace: true });
    }
  },
  component: AppLayout,
});

function AppLayout() {
  return (
    <RequirePortalSession>
      <DeveloperAppShell>
        <OrganizationStatusBanner />
        <Outlet />
      </DeveloperAppShell>
    </RequirePortalSession>
  );
}
