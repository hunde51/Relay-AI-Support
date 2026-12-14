import { createFileRoute } from "@tanstack/react-router";
import { BookOpen, Search, Upload, RefreshCw, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { authFetch } from "@/lib/api/client";
import {
  useKBDocuments,
  useKBSources,
  useKBChunks,
  useKBSearch,
  useIngestDocument,
  keys,
} from "@/lib/queries";

export const Route = createFileRoute("/_app/knowledge-base")({
  head: () => ({
    meta: [
      { title: "Knowledge Base — RelayAI" },
      { name: "description", content: "Company knowledge sources and documents for AI retrieval." },
    ],
  }),
  component: KB,
});

type KBDoc = {
  id: string;
  title: string;
  content_type: string;
  status: string;
  file_size_bytes: number | null;
  error_message: string | null;
  created_at: string;
};
type SearchResult = { chunk_id: string; source: string; content: string; score: number };

const BASE = import.meta.env.VITE_API_BASE_URL ?? "http://localhost:8000";
const MAX_FILE_BYTES = 20 * 1024 * 1024; // 20 MB
const ALLOWED_TYPES = ["text/plain", "text/markdown", "application/pdf"];
const ALLOWED_EXT = [".txt", ".md", ".pdf"];

function KB() {
  const qc = useQueryClient();
  const [query, setQuery] = useState("");
  const [committed, setCommitted] = useState("");
  const [selectedDocId, setSelectedDocId] = useState<string | null>(null);
  const fileRef = useRef<HTMLInputElement>(null);

  const { data: docs = [], isLoading } = useKBDocuments();
  const { data: sources = [] } = useKBSources();
  const { data: chunks = [] } = useKBChunks(selectedDocId);
  const { data: searchData, isFetching: searching } = useKBSearch(committed);
  const ingest = useIngestDocument();

  useEffect(() => {
    if (!selectedDocId && docs.length > 0) {
      setSelectedDocId((docs as KBDoc[])[0].id);
    }
  }, [docs, selectedDocId]);

  const upload = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;
    e.target.value = "";

    // Client-side validation
    const ext = "." + (file.name.split(".").pop() ?? "").toLowerCase();
    if (!ALLOWED_EXT.includes(ext) && !ALLOWED_TYPES.includes(file.type)) {
      toast.error(`Unsupported file type. Allowed: ${ALLOWED_EXT.join(", ")}`);
      return;
    }
    if (file.size > MAX_FILE_BYTES) {
      toast.error("File is too large. Maximum size is 20 MB.");
      return;
    }

    const form = new FormData();
    form.append("file", file);

    const token =
      typeof window !== "undefined"
        ? (localStorage.getItem("VITE_CURRENT_USER_TOKEN") ?? import.meta.env.VITE_CURRENT_USER_TOKEN)
        : import.meta.env.VITE_CURRENT_USER_TOKEN;

    const headers: Record<string, string> = {};
    if (token) headers["Authorization"] = `Bearer ${token}`;

    try {
      const res = await authFetch(`${BASE}/knowledge/documents/upload`, {
        method: "POST",
        headers,
        body: form,
      });
      if (!res.ok) {
        const body = await res.json().catch(() => null);
        const msg = body?.detail ?? `Upload failed (${res.status})`;
        toast.error(typeof msg === "string" ? msg : "Upload failed");
        return;
      }
      toast.success("Document uploaded — click Ingest to index it");
    } catch {
      toast.error("Upload failed — check your connection and try again");
    }

    qc.invalidateQueries({ queryKey: keys.kbDocuments });
    qc.invalidateQueries({ queryKey: keys.kbSources });
  };

  const results = committed ? (searchData?.results as SearchResult[] | undefined) ?? [] : null;
  const selectedDoc = (docs as KBDoc[]).find((d) => d.id === selectedDocId) ?? null;

  return (
    <div className="px-3 md:px-8 py-4 md:py-8 space-y-4 md:space-y-6 max-w-[1200px] mx-auto overflow-x-hidden">
      <header className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
        <div>
          <h1 className="text-xl md:text-2xl font-semibold tracking-tight">Knowledge base</h1>
          <p className="text-xs md:text-sm text-muted-foreground">Source of truth for AI retrieval and agent answers.</p>
        </div>
        <div className="flex items-center gap-2 self-end sm:self-auto">
          <button
            onClick={() => {
              qc.invalidateQueries({ queryKey: keys.kbDocuments });
              qc.invalidateQueries({ queryKey: keys.kbSources });
              if (selectedDocId) qc.invalidateQueries({ queryKey: keys.kbChunks(selectedDocId) });
            }}
            className="flex h-8 w-8 items-center justify-center rounded-lg border border-border hover:bg-accent"
            title="Refresh"
          >
            <RefreshCw className="h-3.5 w-3.5 text-muted-foreground" />
          </button>
          <button
            onClick={() => fileRef.current?.click()}
            className="inline-flex items-center gap-1.5 md:gap-2 rounded-lg bg-primary px-3 py-2 text-xs md:text-sm font-medium text-primary-foreground"
          >
            <Upload className="h-4 w-4" /> Upload
          </button>
        <input ref={fileRef} type="file" accept=".txt,.md,.pdf" className="hidden" onChange={upload} />
        </div>
      </header>

      {sources.length > 0 && (
        <section className="rounded-xl border border-border bg-card p-4">
          <div className="mb-2 text-xs font-semibold uppercase tracking-wider text-muted-foreground">Sources</div>
          <div className="flex flex-wrap gap-2">
            {sources.map((source) => (
              <span
                key={source.id}
                className="inline-flex items-center gap-2 rounded-full border border-border bg-background px-3 py-1 text-xs"
              >
                <span className="font-medium">{source.name}</span>
                <span className="text-muted-foreground">{source.source_type}</span>
                <span className="text-muted-foreground">{source.status}</span>
              </span>
            ))}
          </div>
        </section>
      )}

      <div className="flex items-center gap-2">
        <div className="flex flex-1 items-center gap-2 rounded-lg border border-border bg-card px-3 py-2">
          <Search className="h-4 w-4 text-muted-foreground shrink-0" />
          <input
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            onKeyDown={(e) => e.key === "Enter" && setCommitted(query)}
            className="flex-1 bg-transparent text-sm outline-none placeholder:text-muted-foreground"
            placeholder="Search knowledge base…"
          />
          {query && (
            <button
              onClick={() => {
                setQuery("");
                setCommitted("");
              }}
            >
              <X className="h-3.5 w-3.5 text-muted-foreground" />
            </button>
          )}
        </div>
        <button
          onClick={() => setCommitted(query)}
          disabled={searching}
          className="rounded-lg bg-primary px-4 py-2 text-sm font-medium text-primary-foreground disabled:opacity-60"
        >
          {searching ? "…" : "Search"}
        </button>
      </div>

      {results !== null ? (
        <div className="space-y-2">
          <div className="text-xs text-muted-foreground">
            {results.length} result{results.length !== 1 ? "s" : ""} for "{committed}"
          </div>
          {results.length === 0 && <p className="text-sm text-muted-foreground">No matching chunks found.</p>}
          {results.map((r) => (
            <div key={r.chunk_id} className="rounded-xl border border-border bg-card p-4 space-y-2">
              <div className="flex items-center justify-between text-xs text-muted-foreground">
                <span className="font-medium text-foreground">{r.source}</span>
                <span className="font-mono">score {r.score?.toFixed(3)}</span>
              </div>
              <p className="text-sm leading-relaxed line-clamp-3">{r.content}</p>
              <div className="text-[10px] uppercase tracking-wider text-muted-foreground">
                citation: <span className="font-mono">{r.chunk_id}</span>
              </div>
            </div>
          ))}
        </div>
      ) : isLoading ? (
        <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
          {Array.from({ length: 4 }).map((_, i) => (
            <div key={i} className="h-20 rounded-xl shimmer" />
          ))}
        </div>
      ) : (docs as KBDoc[]).length === 0 ? (
        <div className="flex flex-col items-center justify-center py-24 gap-2 text-muted-foreground">
          <BookOpen className="h-8 w-8 opacity-30" />
          <p className="text-sm">No documents yet. Upload a file to get started.</p>
        </div>
      ) : (
        <div className="flex flex-col lg:grid lg:grid-cols-[1fr_360px] gap-4">
          <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
            {(docs as KBDoc[]).map((d) => (
              <button
                key={d.id}
                onClick={() => setSelectedDocId(d.id)}
                className={[
                  "group rounded-xl border bg-card p-4 text-left transition-colors",
                  selectedDocId === d.id ? "border-primary/40 ring-1 ring-primary/20" : "border-border hover:border-primary/30",
                ].join(" ")}
              >
                <div className="flex items-start gap-3">
                  <div className="flex h-9 w-9 items-center justify-center rounded-lg bg-primary/10 text-primary shrink-0">
                    <BookOpen className="h-4 w-4" />
                  </div>
                  <div className="min-w-0 flex-1">
                    <div className="font-medium truncate">{d.title}</div>
                    <div className="text-xs text-muted-foreground">
                      {d.content_type} · {d.status}
                    </div>
                  </div>
                  {d.status !== "ingested" && (
                    <span className="rounded-full border border-border px-2 py-0.5 text-[10px] text-muted-foreground">
                      ingestable
                    </span>
                  )}
                </div>
              </button>
            ))}
          </div>

          <aside className="rounded-xl border border-border bg-card p-4">
            <div className="flex items-center justify-between gap-3">
              <div>
                <div className="text-sm font-semibold">Document chunks</div>
                <div className="text-xs text-muted-foreground">
                  {selectedDoc ? selectedDoc.title : "Select a document"}
                </div>
              </div>
              {selectedDoc && selectedDoc.status !== "ingested" && (
                <button
                  onClick={() => ingest.mutate(selectedDoc.id)}
                  disabled={ingest.isPending}
                  className="rounded-md border border-border px-2 py-1 text-xs hover:bg-accent disabled:opacity-50"
                >
                  {ingest.isPending ? "…" : "Ingest"}
                </button>
              )}
            </div>

            <div className="mt-4 space-y-3">
              {chunks.length === 0 ? (
                <p className="text-sm text-muted-foreground">No chunks available for this document yet.</p>
              ) : (
                chunks.map((chunk) => (
                  <div key={chunk.id} className="rounded-lg border border-border bg-background p-3">
                    <div className="flex items-center justify-between text-[10px] uppercase tracking-wider text-muted-foreground">
                      <span className="font-mono">chunk {chunk.chunk_index}</span>
                      <span className="font-mono">{chunk.token_count ?? "?"} tokens</span>
                    </div>
                    <p className="mt-2 text-sm leading-relaxed line-clamp-4">{chunk.content}</p>
                    <div className="mt-2 text-[10px] text-muted-foreground">
                      citation: <span className="font-mono">{chunk.id}</span>
                    </div>
                  </div>
                ))
              )}
            </div>
          </aside>
        </div>
      )}
    </div>
  );
}
