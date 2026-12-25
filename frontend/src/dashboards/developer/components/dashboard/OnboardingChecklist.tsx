import { Link } from "@tanstack/react-router";
import { CheckCircle2, Circle, ArrowRight } from "lucide-react";
import { useApiKeys, useKBDocuments, useRequestHistory, useUsageSummary } from "@/lib/queries";
import { cn } from "@/lib/utils";

interface ChecklistItem {
  id: string;
  label: string;
  to: string;
  done: boolean;
}

/** First-run steps; hides itself once every step is done. */
export function OnboardingChecklist() {
  const { data: apiKeys = [] } = useApiKeys();
  const { data: kbDocs = [] } = useKBDocuments();
  const { data: usage } = useUsageSummary();
  // Request logs are admin-only (doc 16); other roles use this month's request counts.
  const { data: requestPage } = useRequestHistory({ page_size: 1 }, usage?.costs_visible === true);

  const hasKey = apiKeys.some((k) => k.is_active);
  const hasDoc = (kbDocs as unknown[]).length > 0;
  const hasRequest =
    (requestPage?.total ?? 0) > 0 ||
    (usage?.api_requests ?? 0) + (usage?.test_environment?.api_requests ?? 0) > 0;

  const items: ChecklistItem[] = [
    { id: "create-key", label: "Create an API key", to: "/api-keys", done: hasKey },
    { id: "first-request", label: "Make your first API request", to: "/usage", done: hasRequest },
    { id: "add-knowledge", label: "Add company knowledge", to: "/knowledge-base", done: hasDoc },
  ];

  const doneCount = items.filter((i) => i.done).length;
  if (doneCount === items.length) return null;

  return (
    <section
      aria-label="Get started"
      className="rounded-xl border border-border bg-card p-3 md:p-4"
    >
      <div className="mb-2 flex items-center justify-between">
        <h2 className="text-sm font-semibold">Get started</h2>
        <span className="text-xs text-muted-foreground">
          {doneCount} of {items.length} done
        </span>
      </div>
      <ol className="grid grid-cols-1 gap-2 md:grid-cols-3">
        {items.map((item) => (
          <li key={item.id}>
            {item.done ? (
              <div className="flex items-center gap-2 rounded-lg px-3 py-2 text-sm text-muted-foreground">
                <CheckCircle2 className="h-4 w-4 shrink-0 text-primary" aria-hidden="true" />
                <span className="line-through">{item.label}</span>
                <span className="sr-only">(done)</span>
              </div>
            ) : (
              <Link
                to={item.to}
                className={cn(
                  "group flex items-center gap-2 rounded-lg bg-muted/40 px-3 py-2 text-sm",
                  "transition-colors hover:bg-muted",
                )}
              >
                <Circle className="h-4 w-4 shrink-0 text-muted-foreground" aria-hidden="true" />
                <span className="flex-1">{item.label}</span>
                <ArrowRight
                  className="h-3.5 w-3.5 text-muted-foreground group-hover:text-foreground"
                  aria-hidden="true"
                />
              </Link>
            )}
          </li>
        ))}
      </ol>
    </section>
  );
}
