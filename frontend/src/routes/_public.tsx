import { createFileRoute, Outlet } from "@tanstack/react-router";
import { PublicNavbar } from "@/components/public-site/PublicNavbar";
import { PublicFooter } from "@/components/public-site/PublicFooter";

export const Route = createFileRoute("/_public")({
  component: PublicLayout,
});

function PublicLayout() {
  return (
    <div className="public-theme flex min-h-screen flex-col">
      <PublicNavbar />
      <main className="flex-1">
        <Outlet />
      </main>
      <PublicFooter />
    </div>
  );
}
