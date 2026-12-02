import { FileText, Trash2, RefreshCw } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { IngestionStatusBadge } from "../knowledge/IngestionStatusBadge";
import { EmptyState } from "@/components/shared/EmptyState";
import { toast } from "sonner";
import { useIngestDocument } from "@/lib/queries";
import { getApiErrorMessage } from "@/lib/api/client";

export interface KnowledgeDocument {
  id: string;
  title: string;
  content_type: string;
  status: string;
  file_size_bytes: number | null;
  error_message: string | null;
  source_id: string | null;
  created_at: string;
  updated_at: string;
}

function formatBytes(bytes: number | null) {
  if (bytes == null) return "—";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

interface KnowledgeDocumentTableProps {
  documents: KnowledgeDocument[];
  loading: boolean;
  onDelete?: (id: string) => void;
  onUpload?: () => void;
}

export function KnowledgeDocumentTable({ documents, loading, onDelete, onUpload }: KnowledgeDocumentTableProps) {
  const ingest = useIngestDocument();

  async function handleRetry(id: string) {
    try {
      await ingest.mutateAsync(id);
      toast.success("Ingestion queued");
    } catch (err) {
      toast.error(getApiErrorMessage(err));
    }
  }

  if (loading) {
    return (
      <div className="space-y-2">
        {[1, 2, 3].map((i) => (
          <Skeleton key={i} className="h-12 w-full rounded-lg" />
        ))}
      </div>
    );
  }

  if (documents.length === 0) {
    return (
      <EmptyState
        icon={<FileText className="h-5 w-5" />}
        title="No documents yet"
        description="Upload a document to start building your company knowledge base."
        action={onUpload ? { label: "Upload a document", onClick: onUpload } : undefined}
      />
    );
  }

  return (
    <div className="rounded-lg border border-border overflow-hidden">
      <table className="w-full text-sm">
        <thead>
          <tr className="border-b border-border bg-muted/40">
            <th className="text-left px-4 py-2.5 font-medium text-muted-foreground text-xs">Document</th>
            <th className="text-left px-4 py-2.5 font-medium text-muted-foreground text-xs hidden sm:table-cell">Size</th>
            <th className="text-left px-4 py-2.5 font-medium text-muted-foreground text-xs">Status</th>
            <th className="text-left px-4 py-2.5 font-medium text-muted-foreground text-xs hidden md:table-cell">Added</th>
            <th className="text-right px-4 py-2.5 font-medium text-muted-foreground text-xs">Actions</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-border">
          {documents.map((doc) => (
            <tr key={doc.id} className="hover:bg-accent/30 transition-colors">
              <td className="px-4 py-3">
                <div className="flex items-center gap-2">
                  <FileText className="h-4 w-4 text-muted-foreground shrink-0" />
                  <div className="min-w-0">
                    <div className="font-medium truncate max-w-[200px]">{doc.title}</div>
                    {doc.error_message && (
                      <div className="text-xs text-destructive truncate max-w-[200px]">{doc.error_message}</div>
                    )}
                  </div>
                </div>
              </td>
              <td className="px-4 py-3 text-xs text-muted-foreground hidden sm:table-cell">
                {formatBytes(doc.file_size_bytes)}
              </td>
              <td className="px-4 py-3">
                <IngestionStatusBadge status={doc.status} />
              </td>
              <td className="px-4 py-3 text-xs text-muted-foreground hidden md:table-cell">
                {new Date(doc.created_at).toLocaleDateString(undefined, { year: "numeric", month: "short", day: "numeric" })}
              </td>
              <td className="px-4 py-3 text-right">
                <div className="inline-flex gap-1">
                  {doc.status === "failed" && (
                    <Button
                      size="icon"
                      variant="ghost"
                      className="h-7 w-7"
                      onClick={() => handleRetry(doc.id)}
                      disabled={ingest.isPending}
                      title="Retry ingestion"
                    >
                      <RefreshCw className="h-3.5 w-3.5" />
                    </Button>
                  )}
                  {onDelete && (
                    <Button
                      size="icon"
                      variant="ghost"
                      className="h-7 w-7 text-muted-foreground hover:text-destructive"
                      onClick={() => onDelete(doc.id)}
                      title="Delete document"
                    >
                      <Trash2 className="h-3.5 w-3.5" />
                    </Button>
                  )}
                </div>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
