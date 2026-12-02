import { cn } from "@/lib/utils";

const statusConfig = {
  active:    { label: "Active",    cls: "bg-green-100 text-green-700 dark:bg-green-900/40 dark:text-green-300" },
  suspended: { label: "Suspended", cls: "bg-red-100 text-red-700 dark:bg-red-900/40 dark:text-red-300" },
  closed:    { label: "Closed",    cls: "bg-muted text-muted-foreground" },
};

export function CompanyStatusBadge({ status }: { status: string }) {
  const cfg = statusConfig[status as keyof typeof statusConfig] ?? { label: status, cls: "bg-muted text-muted-foreground" };
  return (
    <span className={cn("inline-flex items-center rounded-full px-2 py-0.5 text-xs font-medium", cfg.cls)}>
      {cfg.label}
    </span>
  );
}
