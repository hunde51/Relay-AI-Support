import { createFileRoute, Link } from "@tanstack/react-router";
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Building2, Search } from "lucide-react";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import { adminApi } from "@/lib/api/adminClient";
import { CompanyStatusBadge } from "@/dashboards/admin/components/companies/CompanyStatusBadge";

export const Route = createFileRoute("/platform-admin/companies")({
  head: () => ({ meta: [{ title: "Companies — RelayAI Admin" }] }),
  component: CompaniesPage,
});

function CompaniesPage() {
  const [search, setSearch] = useState("");
  const [committed, setCommitted] = useState("");
  const [status, setStatus] = useState("all");
  const [plan, setPlan] = useState("all");
  const [page, setPage] = useState(1);

  const { data, isLoading } = useQuery({
    queryKey: ["platform", "companies", { committed, status, plan, page }],
    queryFn: () => adminApi.companies({
      page,
      page_size: 25,
      search: committed || undefined,
      status: status !== "all" ? status : undefined,
      plan: plan !== "all" ? plan : undefined,
    }),
    staleTime: 30_000,
  });

  function handleSearch(e: React.FormEvent) {
    e.preventDefault();
    setCommitted(search);
    setPage(1);
  }

  return (
    <div className="px-4 md:px-8 py-6 space-y-6 max-w-6xl mx-auto">
      <header>
        <h1 className="text-xl md:text-2xl font-semibold tracking-tight flex items-center gap-2">
          <Building2 className="h-5 w-5 text-muted-foreground" />
          Companies
        </h1>
        <p className="text-sm text-muted-foreground mt-1">All API customer companies.</p>
      </header>

      <div className="flex flex-wrap gap-2">
        <form onSubmit={handleSearch} className="flex gap-2 flex-1 min-w-[200px]">
          <div className="relative flex-1">
            <Search className="absolute left-3 top-1/2 -translate-y-1/2 h-3.5 w-3.5 text-muted-foreground" />
            <Input
              className="pl-8 h-8 text-xs"
              placeholder="Search by name, slug, or ID…"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
            />
          </div>
          <button type="submit" className="rounded border border-border px-3 py-1 text-xs hover:bg-accent">Search</button>
        </form>

        <Select value={status} onValueChange={(v) => { setStatus(v); setPage(1); }}>
          <SelectTrigger className="h-8 w-32 text-xs"><SelectValue /></SelectTrigger>
          <SelectContent>
            <SelectItem value="all">All statuses</SelectItem>
            <SelectItem value="active">Active</SelectItem>
            <SelectItem value="suspended">Suspended</SelectItem>
          </SelectContent>
        </Select>

        <Select value={plan} onValueChange={(v) => { setPlan(v); setPage(1); }}>
          <SelectTrigger className="h-8 w-32 text-xs"><SelectValue /></SelectTrigger>
          <SelectContent>
            <SelectItem value="all">All plans</SelectItem>
            <SelectItem value="starter">Starter</SelectItem>
            <SelectItem value="growth">Growth</SelectItem>
            <SelectItem value="business">Business</SelectItem>
            <SelectItem value="enterprise">Enterprise</SelectItem>
          </SelectContent>
        </Select>
      </div>

      {isLoading ? (
        <div className="space-y-2">{[1,2,3,4,5].map(i => <Skeleton key={i} className="h-12 w-full rounded" />)}</div>
      ) : (
        <>
          <div className="rounded-lg border border-border overflow-hidden">
            <table className="w-full text-sm">
              <thead>
                <tr className="border-b border-border bg-muted/40">
                  <th className="text-left px-4 py-2.5 text-xs font-medium text-muted-foreground">Company</th>
                  <th className="text-left px-4 py-2.5 text-xs font-medium text-muted-foreground hidden sm:table-cell">Plan</th>
                  <th className="text-left px-4 py-2.5 text-xs font-medium text-muted-foreground">Status</th>
                  <th className="text-left px-4 py-2.5 text-xs font-medium text-muted-foreground hidden md:table-cell">Created</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-border">
                {(data?.items ?? []).map((co) => (
                  <tr key={co.id} className="hover:bg-accent/30 transition-colors">
                    <td className="px-4 py-3">
                      <Link
                        to="/platform-admin/companies/$id"
                        params={{ id: co.id }}
                        className="font-medium hover:underline text-primary"
                      >
                        {co.name}
                      </Link>
                      <div className="text-xs text-muted-foreground font-mono">{co.id}</div>
                    </td>
                    <td className="px-4 py-3 hidden sm:table-cell">
                      <span className="rounded bg-muted px-1.5 py-0.5 text-xs capitalize">{co.plan}</span>
                    </td>
                    <td className="px-4 py-3">
                      <CompanyStatusBadge status={co.status} />
                    </td>
                    <td className="px-4 py-3 text-xs text-muted-foreground hidden md:table-cell">
                      {new Date(co.created_at).toLocaleDateString()}
                    </td>
                  </tr>
                ))}
                {data?.items.length === 0 && (
                  <tr>
                    <td colSpan={4} className="px-4 py-8 text-center text-sm text-muted-foreground">
                      No companies match the current filters.
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>

          {data && data.pages > 1 && (
            <div className="flex items-center justify-between text-xs text-muted-foreground">
              <span>Page {page} of {data.pages} · {data.total} companies</span>
              <div className="flex gap-2">
                <button disabled={page <= 1} onClick={() => setPage(p => p - 1)}
                  className="rounded border border-border px-2 py-1 hover:bg-accent disabled:opacity-40">Previous</button>
                <button disabled={page >= data.pages} onClick={() => setPage(p => p + 1)}
                  className="rounded border border-border px-2 py-1 hover:bg-accent disabled:opacity-40">Next</button>
              </div>
            </div>
          )}
        </>
      )}
    </div>
  );
}
