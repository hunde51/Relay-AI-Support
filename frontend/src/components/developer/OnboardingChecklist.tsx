import { Link } from "@tanstack/react-router";
import { CheckCircle2, Circle, Key, BookOpen, Zap, ArrowRight } from "lucide-react";
import { useApiKeys, useKBDocuments, useRequestHistory, useUsageSummary } from "@/lib/queries";
import { cn } from "@/lib/utils";

interface ChecklistItem {
  id: string;
  label: string;
  description: string;
  to: string;
  linkLabel: string;
  icon: typeof Key;
  done: boolean;
}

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
    {
      id: "create-key",
      label: "Create an API key",
      description: "Generate a scoped key to authenticate your backend requests.",
      to: "/api-keys",
      linkLabel: "Go to API Keys",
      icon: Key,
      done: hasKey,
    },
    {
      id: "first-request",
      label: "Make your first API request",
      description: "Call a RelayAI endpoint from your server using your key.",
      to: "/usage",
      linkLabel: "View activity",
      icon: Zap,
      done: hasRequest,
    },
    {
      id: "add-knowledge",
      label: "Add company knowledge",
      description: "Upload a document to ground AI responses in your company's data.",
      to: "/knowledge-base",
      linkLabel: "Open Knowledge",
      icon: BookOpen,
      done: hasDoc,
    },
  ];

  const doneCount = items.filter((i) => i.done).length;
  if (doneCount === items.length) return null; // completed — hide

  return (
    <div className="rounded-xl border border-border bg-card p-4 md:p-5">
      <div className="flex items-center justify-between mb-4">
        <div>
          <h2 className="text-sm font-semibold">Get started</h2>
          <p className="text-xs text-muted-foreground mt-0.5">{doneCount} of {items.length} steps complete</p>
        </div>
        <div className="flex gap-1">
          {items.map((item) => (
            <span
              key={item.id}
              className={cn(
                "h-1.5 w-6 rounded-full",
                item.done ? "bg-primary" : "bg-muted"
              )}
            />
          ))}
        </div>
      </div>

      <div className="space-y-2">
        {items.map((item) => {
          const Icon = item.icon;
          return (
            <div
              key={item.id}
              className={cn(
                "flex items-start gap-3 rounded-lg px-3 py-3 transition-colors",
                item.done ? "opacity-50" : "bg-muted/40"
              )}
            >
              <div className="mt-0.5 shrink-0">
                {item.done ? (
                  <CheckCircle2 className="h-4 w-4 text-primary" />
                ) : (
                  <Circle className="h-4 w-4 text-muted-foreground" />
                )}
              </div>
              <div className="flex-1 min-w-0">
                <div className="text-sm font-medium line-through-if-done">
                  {item.done ? (
                    <span className="line-through text-muted-foreground">{item.label}</span>
                  ) : (
                    item.label
                  )}
                </div>
                {!item.done && (
                  <p className="text-xs text-muted-foreground mt-0.5">{item.description}</p>
                )}
              </div>
              {!item.done && (
                <Link
                  to={item.to}
                  className="shrink-0 inline-flex items-center gap-1 text-xs font-medium text-primary hover:underline"
                >
                  {item.linkLabel}
                  <ArrowRight className="h-3 w-3" />
                </Link>
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
}
