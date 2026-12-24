import { Moon, Sun } from "lucide-react";
import { usePublicTheme } from "@/lib/public-theme";
import { cn } from "@/lib/utils";

/** Switches the whole public website between dark (default) and light. */
export function ThemeToggle({ className }: { className?: string }) {
  const [theme, toggle] = usePublicTheme();
  const next = theme === "dark" ? "light" : "dark";
  return (
    <button
      type="button"
      onClick={toggle}
      aria-label={`Switch to ${next} theme`}
      title={`Switch to ${next} theme`}
      className={cn(
        "inline-flex h-10 w-10 items-center justify-center rounded-lg border border-line text-ink-muted transition-colors duration-150 hover:border-line-strong hover:text-ink focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand",
        className,
      )}
    >
      {theme === "dark" ? (
        <Sun className="h-4 w-4" aria-hidden="true" />
      ) : (
        <Moon className="h-4 w-4" aria-hidden="true" />
      )}
    </button>
  );
}
