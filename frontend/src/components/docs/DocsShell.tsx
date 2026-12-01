import { useMemo, useState, type ReactNode } from "react";
import { Link, useRouterState } from "@tanstack/react-router";
import { ArrowLeft, ArrowRight, ChevronDown, Menu, Search, X } from "lucide-react";
import { DOC_PAGES, getDocNavNeighbors, type DocPageMeta } from "@/lib/public-content/docsData";
import { cn } from "@/lib/utils";

const GROUPS: DocPageMeta["group"][] = ["Overview", "Guides", "Reference"];

export function DocsShell({ children }: { children: ReactNode }) {
  const pathname = useRouterState({ select: (s) => s.location.pathname });
  const [searchQuery, setSearchQuery] = useState("");
  const [mobileNavOpen, setMobileNavOpen] = useState(false);
  const [openGroups, setOpenGroups] = useState<Record<string, boolean>>({
    Overview: true,
    Guides: true,
    Reference: true,
  });

  const normalizedPath = pathname === "/docs/" ? "/docs" : pathname;
  const { prev, next, current } = getDocNavNeighbors(normalizedPath as DocPageMeta["to"]);

  const searchResults = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    if (!q) return [];
    return DOC_PAGES.flatMap((page) => {
      const pageMatches =
        page.title.toLowerCase().includes(q) ||
        page.summary.toLowerCase().includes(q) ||
        page.keywords.some((k) => k.includes(q));
      const matchingHeadings = page.headings.filter((h) => h.label.toLowerCase().includes(q));
      const items: Array<{ page: DocPageMeta; headingId?: string; headingLabel?: string }> = [];
      if (pageMatches) items.push({ page });
      for (const h of matchingHeadings) {
        items.push({ page, headingId: h.id, headingLabel: h.label });
      }
      return items;
    }).slice(0, 8);
  }, [searchQuery]);

  const toggleGroup = (group: string) => {
    setOpenGroups((prevMap) => ({ ...prevMap, [group]: !prevMap[group] }));
  };

  const renderSidebarContent = (onNavigate?: () => void) => (
    <div className="space-y-5">
      <div className="relative">
        <Search className="pointer-events-none absolute left-2.5 top-2.5 h-3.5 w-3.5 text-[#696969]" />
        <input
          type="search"
          value={searchQuery}
          onChange={(e) => setSearchQuery(e.target.value)}
          placeholder="Filter docs index…"
          aria-label="Filter documentation index"
          className="w-full rounded-md border border-[#E6E3DD] bg-white py-1.5 pl-8 pr-3 text-xs text-[#191919] placeholder:text-[#8E8A82] focus:border-[#9C3D32] focus:outline-none focus:ring-2 focus:ring-[#9C3D32]/20"
        />
        {searchQuery.trim() && (
          <div className="mt-2 rounded-md border border-[#E6E3DD] bg-white p-1.5 shadow-sm">
            {searchResults.length === 0 ? (
              <p className="px-2 py-2 text-xs text-[#696969]">No matching sections found.</p>
            ) : (
              <ul className="space-y-0.5">
                {searchResults.map((res, i) => (
                  <li key={`${res.page.to}-${res.headingId ?? "top"}-${i}`}>
                    <Link
                      to={res.page.to}
                      hash={res.headingId}
                      onClick={() => {
                        setSearchQuery("");
                        onNavigate?.();
                      }}
                      className="block rounded px-2 py-1.5 text-xs hover:bg-[#F7F6F2]"
                    >
                      <span className="font-medium text-[#191919]">{res.page.title}</span>
                      {res.headingLabel && (
                        <span className="text-[#696969]"> · {res.headingLabel}</span>
                      )}
                    </Link>
                  </li>
                ))}
              </ul>
            )}
          </div>
        )}
      </div>

      {GROUPS.map((group) => {
        const items = DOC_PAGES.filter((p) => p.group === group);
        const expanded = openGroups[group] ?? true;
        return (
          <div key={group} className="space-y-1">
            <button
              type="button"
              onClick={() => toggleGroup(group)}
              aria-expanded={expanded}
              className="flex w-full items-center justify-between px-2 py-1 text-[11px] font-semibold uppercase tracking-wider text-[#696969] hover:text-[#191919]"
            >
              <span>{group}</span>
              <ChevronDown
                className={cn("h-3.5 w-3.5 transition-transform", expanded ? "" : "-rotate-90")}
              />
            </button>
            {expanded && (
              <ul className="space-y-0.5">
                {items.map((item) => {
                  const active = normalizedPath === item.to;
                  return (
                    <li key={item.to}>
                      <Link
                        to={item.to}
                        onClick={onNavigate}
                        className={cn(
                          "block rounded-md px-2.5 py-1.5 text-sm transition-colors",
                          active
                            ? "bg-white font-medium text-[#9C3D32] border border-[#E6E3DD]"
                            : "text-[#696969] hover:bg-[#EFECE5]/70 hover:text-[#191919]",
                        )}
                      >
                        {item.title}
                      </Link>
                    </li>
                  );
                })}
              </ul>
            )}
          </div>
        );
      })}
    </div>
  );

  return (
    <div className="mx-auto max-w-6xl px-4 py-8 sm:px-6 lg:px-8">
      {/* Mobile docs navigation toggle */}
      <div className="mb-6 flex items-center justify-between border-b border-[#E6E3DD] pb-3 lg:hidden">
        <span className="text-xs font-semibold uppercase tracking-wider text-[#696969]">
          Docs · {current.title}
        </span>
        <button
          type="button"
          onClick={() => setMobileNavOpen((v) => !v)}
          aria-expanded={mobileNavOpen}
          className="inline-flex items-center gap-1.5 rounded-md border border-[#E6E3DD] bg-white px-3 py-1.5 text-xs font-medium text-[#191919]"
        >
          {mobileNavOpen ? <X className="h-3.5 w-3.5" /> : <Menu className="h-3.5 w-3.5" />}
          Menu
        </button>
      </div>

      {mobileNavOpen && (
        <div className="mb-8 rounded-lg border border-[#E6E3DD] bg-[#F7F6F2] p-4 lg:hidden">
          {renderSidebarContent(() => setMobileNavOpen(false))}
        </div>
      )}

      <div className="grid grid-cols-1 gap-10 lg:grid-cols-[220px_minmax(0,1fr)_200px]">
        <aside aria-label="Documentation sidebar" className="hidden lg:block">
          <div className="sticky top-24">{renderSidebarContent()}</div>
        </aside>

        <article className="min-w-0">
          <div className="space-y-8">{children}</div>

          <nav
            aria-label="Documentation pagination"
            className="mt-12 grid grid-cols-1 gap-3 border-t border-[#E6E3DD] pt-6 sm:grid-cols-2"
          >
            <div>
              {prev && (
                <Link
                  to={prev.to}
                  className="group flex flex-col rounded-lg border border-[#E6E3DD] bg-white p-4 transition-colors hover:border-[#CFCAC0]"
                >
                  <span className="inline-flex items-center gap-1 text-xs text-[#696969]">
                    <ArrowLeft className="h-3 w-3" /> Previous
                  </span>
                  <span className="mt-1 text-sm font-medium text-[#191919] group-hover:text-[#9C3D32]">
                    {prev.title}
                  </span>
                </Link>
              )}
            </div>
            <div>
              {next && (
                <Link
                  to={next.to}
                  className="group flex flex-col items-end rounded-lg border border-[#E6E3DD] bg-white p-4 text-right transition-colors hover:border-[#CFCAC0]"
                >
                  <span className="inline-flex items-center gap-1 text-xs text-[#696969]">
                    Next <ArrowRight className="h-3 w-3" />
                  </span>
                  <span className="mt-1 text-sm font-medium text-[#191919] group-hover:text-[#9C3D32]">
                    {next.title}
                  </span>
                </Link>
              )}
            </div>
          </nav>
        </article>

        <aside aria-label="On this page" className="hidden lg:block">
          <div className="sticky top-24 space-y-2.5 border-l border-[#E6E3DD] pl-4">
            <div className="text-[11px] font-semibold uppercase tracking-wider text-[#696969]">
              On this page
            </div>
            <ul className="space-y-1.5 text-xs">
              {current.headings.map((h) => (
                <li key={h.id}>
                  <a
                    href={`#${h.id}`}
                    className="block py-0.5 text-[#696969] transition-colors hover:text-[#191919]"
                  >
                    {h.label}
                  </a>
                </li>
              ))}
            </ul>
          </div>
        </aside>
      </div>
    </div>
  );
}
