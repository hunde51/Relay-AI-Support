import { useEffect, useState, type ReactNode } from "react";
import { useNavigate } from "@tanstack/react-router";
import { DeveloperSidebar } from "./DeveloperSidebar";
import { DeveloperMobileSidebar } from "./DeveloperMobileSidebar";
import { DeveloperTopbar } from "./DeveloperTopbar";
import { CommandPalette } from "./CommandPalette";

export function DeveloperAppShell({ children }: { children: ReactNode }) {
  const [cmdOpen, setCmdOpen] = useState(false);
  const [mobileNavOpen, setMobileNavOpen] = useState(false);
  const navigate = useNavigate();

  // Dialogs, menus and sheets render outside the shell; theme <html> while the portal is open.
  useEffect(() => {
    document.documentElement.classList.add("portal-theme");
    return () => document.documentElement.classList.remove("portal-theme");
  }, []);

  useEffect(() => {
    let gPressed = false;
    let gTimer: ReturnType<typeof setTimeout> | undefined;

    function onKey(e: KeyboardEvent) {
      const target = e.target as HTMLElement | null;
      const inField =
        target &&
        (target.tagName === "INPUT" || target.tagName === "TEXTAREA" || target.isContentEditable);

      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setCmdOpen((v) => !v);
        return;
      }
      if (inField) return;
      if (e.key === "/") {
        e.preventDefault();
        setCmdOpen(true);
        return;
      }

      if (e.key.toLowerCase() === "g") {
        gPressed = true;
        clearTimeout(gTimer);
        gTimer = setTimeout(() => (gPressed = false), 900);
        return;
      }
      if (gPressed) {
        gPressed = false;
        const k = e.key.toLowerCase();
        if (k === "d") navigate({ to: "/dashboard" });
        else if (k === "k") navigate({ to: "/api-keys" });
        else if (k === "u") navigate({ to: "/usage" });
      }
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [navigate]);

  return (
    <div className="portal-theme flex min-h-screen w-full overflow-x-clip bg-background text-foreground">
      <DeveloperSidebar />
      <DeveloperMobileSidebar open={mobileNavOpen} onOpenChange={setMobileNavOpen} />
      <div className="flex flex-1 flex-col min-w-0">
        <DeveloperTopbar
          onOpenCommand={() => setCmdOpen(true)}
          onToggleMobileNav={() => setMobileNavOpen((v) => !v)}
        />
        <main className="flex-1 min-w-0">{children}</main>
      </div>
      <CommandPalette open={cmdOpen} onOpenChange={setCmdOpen} />
    </div>
  );
}
