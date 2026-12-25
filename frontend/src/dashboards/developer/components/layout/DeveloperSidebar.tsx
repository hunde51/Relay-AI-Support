import { SidebarBrand, SidebarNav, SidebarPlan } from "./SidebarParts";

/** Desktop sidebar: fixed to the viewport while the page scrolls. */
export function DeveloperSidebar() {
  return (
    <aside className="sticky top-0 hidden h-screen w-60 shrink-0 flex-col border-r border-sidebar-border bg-sidebar text-sidebar-foreground md:flex">
      <SidebarBrand />
      <SidebarNav />
      <SidebarPlan />
    </aside>
  );
}
