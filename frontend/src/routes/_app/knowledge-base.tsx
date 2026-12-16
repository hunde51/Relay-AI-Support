import { createFileRoute } from "@tanstack/react-router";
import { BookOpen, Search, Upload, RefreshCw, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import {
  api,
  authFetch,
  getApiErrorMessage,
  type ApiKnowledgeDocument,
  type ApiKnowledgeSearchResult,
} from "@/lib/api/client";
import {
  useKBDocuments,
  useKBSources,
  useKBChunks,
  useKBSearch,
  useKBJobs,
  useKBVersions,
  useKBDocumentAction,
  keys,
} from "@/lib/queries";
import { IngestionStatusBadge } from "@/dashboards/developer/components/knowledge/IngestionStatusBadge";

export const Route = createFileRoute("/_app/knowledge-base")({
  head: () => ({
    meta: [
      { title: "Knowledge Base — RelayAI" },
      { name: "description", content: "Company knowledge sources and documents for AI retrieval." },
    ],
  }),
  component: KB,
});

const BASE = import.meta.env.VITE_API_BASE_URL ?? "http://localhost:8000";
const MAX_FILE_BYTES = 20 * 1024 * 1024; // 20 MB
const ALLOWED_TYPES = [
  "text/plain",
  "text/markdown",
  "application/pdf",
  "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
];
const ALLOWED_EXT = [".txt", ".md", ".pdf", ".docx"];

function validFile(file: File): boolean {
  const ext = "." + (file.name.split(".").pop() ?? "").toLowerCase();
  if (!ALLOWED_EXT.includes(ext) && !ALLOWED_TYPES.includes(file.type)) {
    toast.error(`This file format is not supported. Allowed: ${ALLOWED_EXT.join(", ")}`);
    return false;
  }
  if (file.size > MAX_FILE_BYTES) {
    toast.error("File is too large. Maximum size is 20 MB.");
    return false;
  }
  return true;
}

function KB() {
  const qc = useQueryClient();
  const [query, setQuery] = useState("");
  const [committed, setCommitted] = useState("");
  const [selectedDocId, setSelectedDocId] = useState<string | null>(null);
  const fileRef = useRef<HTMLInputElement>(null);
  const replaceRef = useRef<HTMLInputElement>(null);

  const { data: docs = [], isLoading } = useKBDocuments();
  const { data: sources = [] } = useKBSources();
  const { data: chunks = [] } = useKBChunks(selectedDocId);
  const { data: jobs = [] } = useKBJobs(selectedDocId);
  const { data: versions = [] } = useKBVersions(selectedDocId);
  const { data: searchData, isFetching: searching } = useKBSearch(committed);

  const run = useKBDocumentAction(
    async ({ label, action }: { label: string; action: () => Promise<unknown> }) => {
      const out = await action();
      return { label, out };
    },
  );

  useEffect(() => {
    if (!selectedDocId && docs.length > 0) setSelectedDocId(docs[0].id);
  }, [docs, selectedDocId]);

  const act = (label: string, action: () => Promise<unknown>, success: string) =>
    run.mutate(
      { label, action },
      {
        onSuccess: ({ out }) => {
          const status = (out as { document?: ApiKnowledgeDocument } | null)?.document?.status;
          const message =
            (out as { message?: string } | null)?.message ??
            (status === "empty_content" || status === "failed"
              ? (out as { document: ApiKnowledgeDocument }).document.error_message
              : null);
          if (message) toast.message(message);
          else toast.success(success);
        },
        onError: (err) => toast.error(getApiErrorMessage(err)),
      },
    );

  const upload = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;
    e.target.value = "";
    if (!validFile(file)) return;

    const form = new FormData();
    form.append("file", file);
    try {
      // Doc 21: upload and start processing in one request.
      const res = await authFetch(`${BASE}/knowledge/documents/upload?ingest=true`, {
        method: "POST",
        body: form,
      });
      if (!res.ok) {
        const body = await res.json().catch(() => null);
        const detail = body?.detail;
        const msg =
          typeof detail === "string"
            ? detail
            : typeof detail?.message === "string"
              ? detail.message
              : `Upload failed (${res.status})`;
        toast.error(msg);
        return;
      }
      const body = await res.json().catch(() => null);
      if ((body?.status === "failed" || body?.status === "empty_content") && body?.error_message) {
        toast.error(body.error_message);
      } else {
        toast.success("Uploaded — processing…");
      }
    } catch {
      toast.error("Upload failed — check your connection and try again");
    }

    qc.invalidateQueries({ queryKey: keys.kbDocuments });
    qc.invalidateQueries({ queryKey: keys.kbSources });
  };

  const replaceFile = (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    e.target.value = "";
    if (!file || !selectedDocId || !validFile(file)) return;
    const id = selectedDocId;
    act(
      "replace",
      () => api.knowledge.replace(id, file),
      "New version uploaded. The current version stays searchable until it is ready.",
    );
  };

  const results = committed ? (searchData?.results ?? []) : null;
  const selectedDoc = docs.find((d) => d.id === selectedDocId) ?? null;
  const activeJob = jobs.find((j) => j.status === "queued" || j.status === "processing") ?? null;
  const lastJob = jobs[0] ?? null;
  const latest = selectedDoc?.latest_version ?? null;
  const busy = run.isPending;
  const deleting = selectedDoc?.status === "deleting";

  return (
    <div className="px-3 md:px-8 py-4 md:py-8 space-y-4 md:space-y-6 max-w-[1200px] mx-auto overflow-x-hidden">
      <header className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
        <div>
          <h1 className="text-xl md:text-2xl font-semibold tracking-tight">Knowledge base</h1>
          <p className="text-xs md:text-sm text-muted-foreground">
            Source of truth for AI retrieval and agent answers.
          </p>
        </div>
        <div className="flex items-center gap-2 self-end sm:self-auto">
          <button
            onClick={() => qc.invalidateQueries({ queryKey: ["kb"] })}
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
          <input
            ref={fileRef}
            type="file"
            accept=".txt,.md,.pdf,.docx"
            className="hidden"
            onChange={upload}
          />
          <input
            ref={replaceRef}
            type="file"
            accept=".txt,.md,.pdf,.docx"
            className="hidden"
            onChange={replaceFile}
          />
        </div>
      </header>

      {sources.length > 0 && (
        <section className="rounded-xl border border-border bg-card p-4">
          <div className="mb-2 text-xs font-semibold uppercase tracking-wider text-muted-foreground">
            Sources
          </div>
          <div className="flex flex-wrap gap-2">
            {sources.map((source) => (
              <span
                key={source.id}
                className="inline-flex items-center gap-2 rounded-full border border-border bg-background px-3 py-1 text-xs"
              >
                <span className="font-medium">{source.name}</span>
                <span className="text-muted-foreground">{source.source_type}</span>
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
            maxLength={2000}
            onChange={(e) => setQuery(e.target.value)}
            onKeyDown={(e) => e.key === "Enter" && setCommitted(query.trim())}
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
          onClick={() => setCommitted(query.trim())}
          disabled={searching}
          className="rounded-lg bg-primary px-4 py-2 text-sm font-medium text-primary-foreground disabled:opacity-60"
        >
          {searching ? "…" : "Search"}
        </button>
      </div>

      {results !== null ? (
        <SearchResults results={results} committed={committed} />
      ) : isLoading ? (
        <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
          {Array.from({ length: 4 }).map((_, i) => (
            <div key={i} className="h-20 rounded-xl shimmer" />
          ))}
        </div>
      ) : docs.length === 0 ? (
        <div className="flex flex-col items-center justify-center py-24 gap-2 text-muted-foreground">
          <BookOpen className="h-8 w-8 opacity-30" />
          <p className="text-sm">No documents yet. Upload a file to get started.</p>
        </div>
      ) : (
        <div className="flex flex-col lg:grid lg:grid-cols-[1fr_360px] gap-4">
          <div className="grid grid-cols-1 md:grid-cols-2 gap-3 content-start">
            {docs.map((d) => (
              <DocumentCard
                key={d.id}
                doc={d}
                selected={selectedDocId === d.id}
                onSelect={() => setSelectedDocId(d.id)}
              />
            ))}
          </div>

          <aside className="rounded-xl border border-border bg-card p-4 space-y-4">
            <div>
              <div className="text-sm font-semibold">Document</div>
              <div className="text-xs text-muted-foreground truncate">
                {selectedDoc ? selectedDoc.title : "Select a document"}
              </div>
            </div>

            {selectedDoc && (
              <>
                {latest && latest.id !== selectedDoc.active_version_id && latest.error_message && (
                  <p className="rounded-md border border-border bg-background p-2 text-xs text-muted-foreground">
                    Version {latest.version_number}: {latest.error_message}
                    {selectedDoc.active_version_id ? " The previous version is still in use." : ""}
                  </p>
                )}
                {lastJob?.status === "failed" && lastJob.kind === "reindex" && lastJob.error && (
                  <p className="rounded-md border border-border bg-background p-2 text-xs text-muted-foreground">
                    Re-index failed: {lastJob.error} The current index is still in use.
                  </p>
                )}

                <div className="flex flex-wrap gap-2">
                  {selectedDoc.status === "pending" && !activeJob && (
                    <ActionButton
                      disabled={busy}
                      onClick={() =>
                        act(
                          "ingest",
                          () => api.knowledge.ingest(selectedDoc.id),
                          "Processing started",
                        )
                      }
                    >
                      Ingest
                    </ActionButton>
                  )}
                  {!activeJob &&
                    (lastJob?.status === "failed" || lastJob?.status === "canceled") &&
                    !deleting && (
                      <ActionButton
                        disabled={busy}
                        onClick={() =>
                          act("retry", () => api.knowledge.retry(selectedDoc.id), "Retry started")
                        }
                      >
                        Retry
                      </ActionButton>
                    )}
                  {selectedDoc.active_version_id && !activeJob && !deleting && (
                    <ActionButton
                      disabled={busy}
                      onClick={() =>
                        act(
                          "reindex",
                          () => api.knowledge.reindex(selectedDoc.id),
                          "Re-index started",
                        )
                      }
                    >
                      Re-index
                    </ActionButton>
                  )}
                  {!activeJob && !deleting && (
                    <ActionButton disabled={busy} onClick={() => replaceRef.current?.click()}>
                      Replace file
                    </ActionButton>
                  )}
                  {activeJob && !activeJob.cancel_requested && (
                    <ActionButton
                      disabled={busy}
                      onClick={() =>
                        act(
                          "cancel",
                          () => api.knowledge.cancelJob(selectedDoc.id, activeJob.id),
                          "Cancellation requested",
                        )
                      }
                    >
                      Cancel processing
                    </ActionButton>
                  )}
                  <ActionButton
                    danger
                    disabled={busy}
                    onClick={() => {
                      if (!window.confirm(`Delete “${selectedDoc.title}” and all its versions?`))
                        return;
                      const id = selectedDoc.id;
                      act("delete", () => api.knowledge.remove(id), "Document deleted");
                      setSelectedDocId(null);
                    }}
                  >
                    {deleting ? "Retry deletion" : "Delete"}
                  </ActionButton>
                </div>

                {activeJob && (
                  <p className="text-xs text-muted-foreground">
                    {activeJob.kind === "reindex" ? "Re-indexing" : "Processing"} ·{" "}
                    {activeJob.status}
                    {activeJob.auto_retries > 0 ? ` · retry ${activeJob.auto_retries} of 3` : ""}
                    {activeJob.cancel_requested ? " · cancelling" : ""}
                  </p>
                )}

                {versions.length > 1 && (
                  <div>
                    <div className="mb-1 text-[10px] font-semibold uppercase tracking-wider text-muted-foreground">
                      Versions
                    </div>
                    <ul className="space-y-1 text-xs">
                      {versions.map((v) => (
                        <li key={v.id} className="flex items-center justify-between gap-2">
                          <span className="truncate">
                            v{v.version_number} · {v.original_filename ?? "file"}
                          </span>
                          <span className="text-muted-foreground shrink-0">
                            {v.is_active ? "active" : v.status}
                          </span>
                        </li>
                      ))}
                    </ul>
                  </div>
                )}
              </>
            )}

            <div className="space-y-3">
              <div className="text-[10px] font-semibold uppercase tracking-wider text-muted-foreground">
                Chunks
              </div>
              {chunks.length === 0 ? (
                <p className="text-sm text-muted-foreground">
                  No chunks available for this document yet.
                </p>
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

function DocumentCard({
  doc,
  selected,
  onSelect,
}: {
  doc: ApiKnowledgeDocument;
  selected: boolean;
  onSelect: () => void;
}) {
  const latest = doc.latest_version;
  const pendingReplacement =
    latest && doc.active_version_id && latest.id !== doc.active_version_id ? latest : null;
  return (
    <button
      onClick={onSelect}
      className={[
        "group rounded-xl border bg-card p-4 text-left transition-colors",
        selected
          ? "border-primary/40 ring-1 ring-primary/20"
          : "border-border hover:border-primary/30",
      ].join(" ")}
    >
      <div className="flex items-start gap-3">
        <div className="flex h-9 w-9 items-center justify-center rounded-lg bg-primary/10 text-primary shrink-0">
          <BookOpen className="h-4 w-4" />
        </div>
        <div className="min-w-0 flex-1 space-y-1">
          <div className="font-medium truncate">{doc.title}</div>
          <div className="flex flex-wrap items-center gap-1.5 text-xs text-muted-foreground">
            <IngestionStatusBadge status={doc.status} />
            {doc.environment === "test" && <span>test data</span>}
            {pendingReplacement?.status === "processing" && <span>new version processing</span>}
          </div>
          {doc.error_message && (doc.status === "failed" || doc.status === "empty_content") && (
            <p className="text-xs text-muted-foreground line-clamp-2">{doc.error_message}</p>
          )}
        </div>
      </div>
    </button>
  );
}

function SearchResults({
  results,
  committed,
}: {
  results: ApiKnowledgeSearchResult[];
  committed: string;
}) {
  return (
    <div className="space-y-2">
      <div className="text-xs text-muted-foreground">
        {results.length} result{results.length !== 1 ? "s" : ""} for "{committed}"
      </div>
      {results.length === 0 && (
        <p className="text-sm text-muted-foreground">No matching chunks found.</p>
      )}
      {results.map((r) => (
        <div key={r.chunk_id} className="rounded-xl border border-border bg-card p-4 space-y-2">
          <div className="flex items-center justify-between text-xs text-muted-foreground">
            <span className="font-medium text-foreground">
              {r.title ?? r.source}
              {r.version_number ? ` · v${r.version_number}` : ""}
            </span>
            <span className="font-mono">score {r.score?.toFixed(3)}</span>
          </div>
          <p className="text-sm leading-relaxed line-clamp-3">{r.content}</p>
          <div className="text-[10px] uppercase tracking-wider text-muted-foreground">
            citation: <span className="font-mono">{r.chunk_id}</span>
          </div>
        </div>
      ))}
    </div>
  );
}

function ActionButton({
  children,
  onClick,
  disabled,
  danger,
}: {
  children: React.ReactNode;
  onClick: () => void;
  disabled?: boolean;
  danger?: boolean;
}) {
  return (
    <button
      onClick={onClick}
      disabled={disabled}
      className={[
        "rounded-md border px-2 py-1 text-xs disabled:opacity-50",
        danger
          ? "border-red-300 text-red-700 hover:bg-red-50 dark:border-red-900 dark:text-red-300 dark:hover:bg-red-950"
          : "border-border hover:bg-accent",
      ].join(" ")}
    >
      {children}
    </button>
  );
}
