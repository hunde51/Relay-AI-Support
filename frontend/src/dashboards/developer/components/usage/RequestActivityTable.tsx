import { cn } from "@/lib/utils";
import { Skeleton } from "@/components/ui/skeleton";
import { type ApiRequestLog } from "@/lib/api/client";
import { EmptyState } from "@/components/shared/EmptyState";
import { Activity } from "lucide-react";

function StatusBadge({ code }: { code: number }) {
  const cls =
    code < 300
      ? "bg-green-100 text-green-700 dark:bg-green-900/40 dark:text-green-300"
      : code < 500
      ? "bg-amber-100 text-amber-700 dark:bg-amber-900/40 dark:text-amber-300"
      : "bg-red-100 text-red-700 dark:bg-red-900/40 dark:text-red-300";
  return (
    <span className={cn("inline-flex items-center rounded px-1.5 py-0.5 text-[10px] font-mono font-medium", cls)}>
      {code}
    </span>
  );
}

function MethodBadge({ method }: { method: string }) {
  const cls: Record<string, string> = {
    GET:    "bg-blue-100 text-blue-700 dark:bg-blue-900/40 dark:text-blue-300",
    POST:   "bg-green-100 text-green-700 dark:bg-green-900/40 dark:text-green-300",
    DELETE: "bg-red-100 text-red-700 dark:bg-red-900/40 dark:text-red-300",
    PATCH:  "bg-purple-100 text-purple-700 dark:bg-purple-900/40 dark:text-purple-300",
    PUT:    "bg-amber-100 text-amber-700 dark:bg-amber-900/40 dark:text-amber-300",
  };
  return (
    <span className={cn("inline-flex items-center rounded px-1.5 py-0.5 text-[10px] font-mono font-medium", cls[method] ?? "bg-muted text-muted-foreground")}>
      {method}
    </span>
  );
}

interface RequestActivityTableProps {
  items: ApiRequestLog[];
  loading: boolean;
  total?: number;
}

export function RequestActivityTable({ items, loading, total }: RequestActivityTableProps) {
  if (loading) {
    return (
      <div className="space-y-2">
        {[1, 2, 3, 4, 5].map((i) => (
          <Skeleton key={i} className="h-10 w-full rounded" />
        ))}
      </div>
    );
  }

  if (items.length === 0) {
    return (
      <EmptyState
        icon={<Activity className="h-5 w-5" />}
        title="No API requests recorded yet"
        description="Requests made with your API keys will appear here once your integration is set up."
      />
    );
  }

  return (
    <div className="rounded-lg border border-border overflow-x-auto">
      <table className="w-full text-xs min-w-[600px]">
        <thead>
          <tr className="border-b border-border bg-muted/40">
            <th className="text-left px-4 py-2.5 font-medium text-muted-foreground">Time</th>
            <th className="text-left px-4 py-2.5 font-medium text-muted-foreground">Method</th>
            <th className="text-left px-4 py-2.5 font-medium text-muted-foreground">Path</th>
            <th className="text-left px-4 py-2.5 font-medium text-muted-foreground">Status</th>
            <th className="text-left px-4 py-2.5 font-medium text-muted-foreground hidden sm:table-cell">Latency</th>
            <th className="text-left px-4 py-2.5 font-medium text-muted-foreground hidden md:table-cell">Env</th>
            <th className="text-left px-4 py-2.5 font-medium text-muted-foreground hidden lg:table-cell">Request ID</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-border">
          {items.map((item) => (
            <tr key={item.id} className="hover:bg-accent/30 transition-colors">
              <td className="px-4 py-2.5 text-muted-foreground whitespace-nowrap">
                {new Date(item.created_at).toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit", second: "2-digit" })}
                <span className="ml-1 text-[10px] text-muted-foreground/60">
                  {new Date(item.created_at).toLocaleDateString(undefined, { month: "short", day: "numeric" })}
                </span>
              </td>
              <td className="px-4 py-2.5">
                <MethodBadge method={item.method} />
              </td>
              <td className="px-4 py-2.5 font-mono text-foreground max-w-[200px] truncate">{item.path}</td>
              <td className="px-4 py-2.5">
                <div className="flex items-center gap-1.5">
                  <StatusBadge code={item.status_code} />
                  {item.error_code && (
                    <span className="text-muted-foreground">{item.error_code}</span>
                  )}
                </div>
              </td>
              <td className="px-4 py-2.5 text-muted-foreground hidden sm:table-cell whitespace-nowrap">
                {item.latency_ms != null ? `${item.latency_ms}ms` : "—"}
              </td>
              <td className="px-4 py-2.5 hidden md:table-cell">
                {item.environment ? (
                  <span className={cn(
                    "rounded px-1.5 py-0.5 text-[10px] font-medium",
                    item.environment === "test"
                      ? "bg-amber-100 text-amber-700"
                      : "bg-muted text-muted-foreground"
                  )}>
                    {item.environment}
                  </span>
                ) : "—"}
              </td>
              <td className="px-4 py-2.5 font-mono text-muted-foreground hidden lg:table-cell">
                {item.request_id}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {total !== undefined && total > items.length && (
        <div className="px-4 py-2.5 border-t border-border text-xs text-muted-foreground">
          Showing {items.length} of {total} requests
        </div>
      )}
    </div>
  );
}
