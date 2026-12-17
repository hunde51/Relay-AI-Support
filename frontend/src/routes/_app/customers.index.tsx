import { createFileRoute, Link } from "@tanstack/react-router";
import { useState } from "react";
import { Search, X, Users, Mail, Building2, ExternalLink, Ticket } from "lucide-react";
import { useCustomers } from "@/lib/queries";
import type { ApiCustomer, CustomerStatus } from "@/lib/api/client";

const PAGE_SIZE = 24;
const STATUS_FILTERS: { value: CustomerStatus | "all"; label: string }[] = [
  { value: "active", label: "Active" },
  { value: "archived", label: "Archived" },
  { value: "all", label: "All" },
];

export const Route = createFileRoute("/_app/customers/")({
  head: () => ({
    meta: [
      { title: "Customers — AI SupportOps Hub" },
      { name: "description", content: "Customer profiles and history." },
    ],
  }),
  component: CustomersPage,
});

function CustomersPage() {
  const [search, setSearch] = useState("");
  const [status, setStatus] = useState<CustomerStatus | "all">("active");
  const [page, setPage] = useState(1);
  const term = search.trim().slice(0, 200);
  const { data, isLoading, error } = useCustomers({
    search: term || undefined,
    status,
    page,
    page_size: PAGE_SIZE,
  });
  const customers = data?.items ?? [];
  const total = data?.total ?? 0;
  const pages = data?.pages ?? 1;

  return (
    <div className="px-3 md:px-8 py-4 md:py-8 space-y-4 md:space-y-6 max-w-[1200px] mx-auto overflow-x-hidden">
      <header>
        <h1 className="text-xl md:text-2xl font-semibold tracking-tight">Customers</h1>
        <p className="text-xs md:text-sm text-muted-foreground">People who raise support tickets.</p>
      </header>

      <div className="flex items-center gap-2 rounded-lg border border-border bg-card px-3 py-2">
        <Search className="h-4 w-4 text-muted-foreground shrink-0" />
        <input
          value={search}
          maxLength={200}
          onChange={(e) => {
            setSearch(e.target.value);
            setPage(1);
          }}
          className="flex-1 bg-transparent text-sm outline-none placeholder:text-muted-foreground"
          placeholder="Search by name, email, company or external ID…"
        />
        {search && (
          <button
            onClick={() => {
              setSearch("");
              setPage(1);
            }}
          >
            <X className="h-3.5 w-3.5 text-muted-foreground" />
          </button>
        )}
        <select
          value={status}
          onChange={(e) => {
            setStatus(e.target.value as CustomerStatus | "all");
            setPage(1);
          }}
          className="rounded-md border border-border bg-background px-2 py-1 text-xs outline-none"
        >
          {STATUS_FILTERS.map((f) => (
            <option key={f.value} value={f.value}>
              {f.label}
            </option>
          ))}
        </select>
        <span className="text-xs text-muted-foreground shrink-0">{total} total</span>
      </div>

      {error && (
        <div className="rounded-lg border border-destructive/30 bg-destructive/10 px-4 py-3 text-sm text-destructive">
          Failed to load customers.
        </div>
      )}

      {isLoading ? (
        <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
          {Array.from({ length: 6 }).map((_, i) => (
            <div key={i} className="h-28 rounded-xl shimmer" />
          ))}
        </div>
      ) : customers.length === 0 ? (
        <div className="flex flex-col items-center justify-center py-24 gap-2 text-muted-foreground">
          <Users className="h-8 w-8 opacity-30" />
          <p className="text-sm">{search ? "No customers match your search." : "No customers yet."}</p>
        </div>
      ) : (
        <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
          {(customers as ApiCustomer[]).map((c) => (
            <Link
              key={c.id}
              to="/customers/$id"
              params={{ id: c.id }}
              className="group rounded-xl border border-border bg-card p-5 transition-colors hover:border-primary/30"
            >
              <div className="flex items-start gap-4">
                <div className="flex h-10 w-10 items-center justify-center rounded-full bg-primary/10 text-primary shrink-0">
                  <Users className="h-4 w-4" />
                </div>
                <div className="min-w-0 flex-1">
                  <div className="flex items-center gap-2">
                    <div className="font-medium truncate group-hover:text-primary transition-colors">
                      {c.name}
                    </div>
                    {c.status !== "active" && (
                      <span className="rounded bg-muted px-1.5 py-0.5 text-[10px] uppercase tracking-wide text-muted-foreground">
                        {c.status}
                      </span>
                    )}
                  </div>
                  <div className="flex items-center gap-1.5 text-xs text-muted-foreground mt-0.5">
                    <Mail className="h-3 w-3" />
                    <span className="truncate">{c.email}</span>
                  </div>
                  {c.company && (
                    <div className="flex items-center gap-1.5 text-xs text-muted-foreground mt-0.5">
                      <Building2 className="h-3 w-3" />
                      <span className="truncate">{c.company}</span>
                    </div>
                  )}
                  <div className="flex items-center gap-1.5 text-xs text-muted-foreground mt-0.5">
                    <Ticket className="h-3 w-3" />
                    <span>
                      {c.ticket_count} ticket{c.ticket_count === 1 ? "" : "s"}
                      {c.last_ticket_at &&
                        ` · last ${new Date(c.last_ticket_at).toLocaleDateString()}`}
                    </span>
                  </div>
                </div>
                <ExternalLink className="h-4 w-4 text-muted-foreground opacity-0 group-hover:opacity-100 transition-opacity shrink-0" />
              </div>
            </Link>
          ))}
        </div>
      )}

      {pages > 1 && (
        <div className="flex items-center justify-center gap-3 text-xs text-muted-foreground">
          <button
            disabled={page <= 1}
            onClick={() => setPage((p) => p - 1)}
            className="rounded-md border border-border px-3 py-1.5 disabled:opacity-40"
          >
            Previous
          </button>
          <span>
            Page {page} of {pages}
          </span>
          <button
            disabled={page >= pages}
            onClick={() => setPage((p) => p + 1)}
            className="rounded-md border border-border px-3 py-1.5 disabled:opacity-40"
          >
            Next
          </button>
        </div>
      )}
    </div>
  );
}
