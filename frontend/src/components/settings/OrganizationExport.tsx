import { Download } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { api, getApiErrorMessage } from "@/lib/api/client";
import { useOrganizationExport, useRequestOrganizationExport } from "@/lib/queries";

/**
 * Doc 20: the owner exports the organization's data (tickets, messages, customers, knowledge
 * documents, members, audit log) as a zip. Available while active, suspended or closing; the
 * download link stays valid for 7 days.
 */
export function OrganizationExport({ isOwner }: { isOwner: boolean }) {
  const { data } = useOrganizationExport(isOwner);
  const requestExport = useRequestOrganizationExport();
  const latest = data?.export ?? null;
  const building = latest?.status === "queued" || latest?.status === "running";

  async function start() {
    try {
      await requestExport.mutateAsync();
      toast.success("Export started");
    } catch (err) {
      toast.error(getApiErrorMessage(err));
    }
  }

  async function download() {
    if (!latest?.download_url) return;
    try {
      const blob = await api.organization.downloadExport(latest.download_url);
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `relayai-export-${latest.id}.zip`;
      a.click();
      URL.revokeObjectURL(url);
    } catch (err) {
      toast.error(getApiErrorMessage(err));
    }
  }

  return (
    <div className="px-5 py-3 text-sm flex flex-wrap items-center justify-between gap-2">
      <div>
        <div className="font-medium">Export data</div>
        <p className="text-xs text-muted-foreground">
          {!isOwner
            ? "Only the owner can export the organization's data."
            : building
              ? "Preparing your export…"
              : latest?.status === "ready" && latest.expires_at
                ? `Export ready — download until ${new Date(latest.expires_at).toLocaleDateString()}.`
                : latest?.status === "failed"
                  ? "The last export failed. Try again."
                  : "Tickets, messages, customers, knowledge documents, members and the audit log as a zip."}
        </p>
      </div>
      {isOwner && (
        <div className="flex gap-2">
          {latest?.status === "ready" && latest.download_url && (
            <Button size="sm" variant="outline" onClick={download}>
              <Download className="h-3.5 w-3.5 mr-1.5" />
              Download
            </Button>
          )}
          <Button
            size="sm"
            variant="outline"
            onClick={start}
            disabled={building || requestExport.isPending}
          >
            {latest ? "New export" : "Export data"}
          </Button>
        </div>
      )}
    </div>
  );
}
