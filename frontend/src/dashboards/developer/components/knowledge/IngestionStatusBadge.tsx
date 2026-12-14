import { cn } from "@/lib/utils";

const statusConfig = {
  pending: { label: "Pending", className: "bg-muted text-muted-foreground" },
  queued: {
    label: "Queued",
    className: "bg-blue-100 text-blue-700 dark:bg-blue-900/40 dark:text-blue-300",
  },
  ingesting: {
    label: "Ingesting",
    className: "bg-amber-100 text-amber-700 dark:bg-amber-900/40 dark:text-amber-300",
  },
  processing: {
    label: "Processing",
    className: "bg-amber-100 text-amber-700 dark:bg-amber-900/40 dark:text-amber-300",
  },
  ingested: {
    label: "Ingested",
    className: "bg-green-100 text-green-700 dark:bg-green-900/40 dark:text-green-300",
  },
  empty_content: {
    label: "No text found",
    className: "bg-orange-100 text-orange-700 dark:bg-orange-900/40 dark:text-orange-300",
  },
  failed: {
    label: "Failed",
    className: "bg-red-100 text-red-700 dark:bg-red-900/40 dark:text-red-300",
  },
  deleting: { label: "Deleting", className: "bg-muted text-muted-foreground" },
  deleted: { label: "Deleted", className: "bg-muted text-muted-foreground" },
};

export function IngestionStatusBadge({ status }: { status: string }) {
  const cfg = statusConfig[status as keyof typeof statusConfig] ?? {
    label: status,
    className: "bg-muted text-muted-foreground",
  };
  return (
    <span
      className={cn(
        "inline-flex items-center rounded-full px-2 py-0.5 text-xs font-medium",
        cfg.className,
      )}
    >
      {cfg.label}
    </span>
  );
}
