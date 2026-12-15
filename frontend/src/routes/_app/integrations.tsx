import { createFileRoute } from "@tanstack/react-router";
import { useState } from "react";
import { Plug, Plus, Trash2, TestTube, Webhook } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Badge } from "@/components/ui/badge";
import { Skeleton } from "@/components/ui/skeleton";
import {
  Dialog, DialogContent, DialogHeader, DialogTitle, DialogFooter, DialogDescription,
} from "@/components/ui/dialog";
import {
  AlertDialog, AlertDialogAction, AlertDialogCancel, AlertDialogContent,
  AlertDialogDescription, AlertDialogFooter, AlertDialogHeader, AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { toast } from "sonner";
import {
  useWebhookEndpoints, useCreateWebhookEndpoint, useDeleteWebhookEndpoint,
  useWebhookDeliveries, useTestWebhookEndpoint, useWebhookEventCatalog,
} from "@/lib/queries";
import { getApiErrorMessage } from "@/lib/api/client";
import { EmptyState } from "@/components/shared/EmptyState";

export const Route = createFileRoute("/_app/integrations")({
  head: () => ({
    meta: [
      { title: "Integrations — RelayAI" },
      { name: "description", content: "Configure webhooks and API integrations." },
    ],
  }),
  component: IntegrationsPage,
});

function IntegrationsPage() {
  const { data: endpoints = [], isLoading: epLoading } = useWebhookEndpoints();
  // Doc 17: the delivery list is paginated; the picker shows the server's event catalog.
  const { data: deliveryPage, isLoading: delLoading } = useWebhookDeliveries({ page_size: 10 });
  const deliveries = deliveryPage?.items ?? [];
  const { data: catalog } = useWebhookEventCatalog();
  const WEBHOOK_EVENTS = catalog?.events ?? [];
  const createEp = useCreateWebhookEndpoint();
  const deleteEp = useDeleteWebhookEndpoint();
  const testEp = useTestWebhookEndpoint();

  const [createOpen, setCreateOpen] = useState(false);
  const [deleteId, setDeleteId] = useState<string | null>(null);
  const [newUrl, setNewUrl] = useState("");
  const [newEvents, setNewEvents] = useState<string[]>(["ticket.resolved"]);

  function toggleEvent(ev: string) {
    setNewEvents((prev) => prev.includes(ev) ? prev.filter((e) => e !== ev) : [...prev, ev]);
  }

  async function handleCreate(e: React.FormEvent) {
    e.preventDefault();
    if (!newUrl.trim()) return;
    try {
      const created = await createEp.mutateAsync({ url: newUrl.trim(), events: newEvents });
      toast.success("Webhook endpoint created", {
        description: `Signing secret (shown once): ${created.secret}`,
        duration: 60_000,
      });
      setCreateOpen(false);
      setNewUrl("");
      setNewEvents(["ticket.resolved"]);
    } catch (err) {
      toast.error(getApiErrorMessage(err));
    }
  }

  async function handleDelete() {
    if (!deleteId) return;
    try {
      await deleteEp.mutateAsync(deleteId);
      toast.success("Endpoint removed");
    } catch (err) {
      toast.error(getApiErrorMessage(err));
    } finally {
      setDeleteId(null);
    }
  }

  async function handleTest(id: string) {
    try {
      await testEp.mutateAsync(id);
      toast.success("Test delivery queued");
    } catch (err) {
      toast.error(getApiErrorMessage(err));
    }
  }

  return (
    <div className="px-3 md:px-8 py-4 md:py-8 space-y-8 max-w-4xl mx-auto">
      <header>
        <h1 className="text-xl md:text-2xl font-semibold tracking-tight flex items-center gap-2">
          <Plug className="h-5 w-5 text-muted-foreground" />
          Integrations
        </h1>
        <p className="text-sm text-muted-foreground mt-1">
          Configure webhooks to receive events from RelayAI in your systems.
        </p>
      </header>

      {/* Webhooks */}
      <section className="space-y-4">
        <div className="flex items-center justify-between">
          <div>
            <h2 className="text-sm font-semibold flex items-center gap-2">
              <Webhook className="h-4 w-4 text-muted-foreground" />
              Webhook endpoints
            </h2>
            <p className="text-xs text-muted-foreground mt-0.5">
              RelayAI will POST a JSON payload to your URL when matching events occur.
            </p>
          </div>
          <Button size="sm" onClick={() => setCreateOpen(true)}>
            <Plus className="h-4 w-4 mr-1.5" />
            Add endpoint
          </Button>
        </div>

        {epLoading ? (
          <div className="space-y-2">
            {[1, 2].map((i) => <Skeleton key={i} className="h-14 w-full rounded-lg" />)}
          </div>
        ) : endpoints.length === 0 ? (
          <EmptyState
            icon={<Webhook className="h-5 w-5" />}
            title="No webhook endpoints"
            description="Add an endpoint to start receiving event notifications."
            action={{ label: "Add endpoint", onClick: () => setCreateOpen(true) }}
          />
        ) : (
          <div className="rounded-lg border border-border divide-y divide-border">
            {endpoints.map((ep) => (
              <div key={ep.id} className="flex items-start gap-3 px-4 py-3">
                <div className="flex-1 min-w-0 space-y-1">
                  <div className="flex items-center gap-2 flex-wrap">
                    <code className="text-xs font-mono break-all">{ep.url}</code>
                    {ep.is_active ? (
                      <Badge variant="outline" className="text-[10px] border-green-500 text-green-600">active</Badge>
                    ) : (
                      <Badge variant="secondary" className="text-[10px]">inactive</Badge>
                    )}
                  </div>
                  <div className="flex flex-wrap gap-1">
                    {ep.events.map((ev) => (
                      <code key={ev} className="text-[10px] bg-muted rounded px-1 py-0.5">{ev}</code>
                    ))}
                  </div>
                </div>
                <div className="flex gap-1 shrink-0">
                  <Button
                    size="icon"
                    variant="ghost"
                    className="h-7 w-7"
                    title="Send test event"
                    onClick={() => handleTest(ep.id)}
                    disabled={testEp.isPending}
                  >
                    <TestTube className="h-3.5 w-3.5" />
                  </Button>
                  <Button
                    size="icon"
                    variant="ghost"
                    className="h-7 w-7 text-muted-foreground hover:text-destructive"
                    title="Remove endpoint"
                    onClick={() => setDeleteId(ep.id)}
                  >
                    <Trash2 className="h-3.5 w-3.5" />
                  </Button>
                </div>
              </div>
            ))}
          </div>
        )}
      </section>

      {/* Recent deliveries */}
      {deliveries.length > 0 && (
        <section className="space-y-3">
          <h2 className="text-sm font-semibold">Recent deliveries</h2>
          {delLoading ? (
            <Skeleton className="h-24 w-full rounded-lg" />
          ) : (
            <div className="rounded-lg border border-border divide-y divide-border">
              {deliveries.slice(0, 10).map((d) => (
                <div key={d.id} className="flex items-center gap-3 px-4 py-2.5 text-xs">
                  <span className={`rounded px-1.5 py-0.5 font-medium ${
                    d.status === "delivered"
                      ? "bg-green-100 text-green-700"
                      : "bg-red-100 text-red-700"
                  }`}>
                    {d.status}
                  </span>
                  <code className="text-muted-foreground">{d.event_type}</code>
                  {d.response_status && (
                    <span className="text-muted-foreground">HTTP {d.response_status}</span>
                  )}
                  <span className="ml-auto text-muted-foreground">
                    {new Date(d.created_at).toLocaleString()}
                  </span>
                </div>
              ))}
            </div>
          )}
        </section>
      )}

      {/* Create dialog */}
      <Dialog open={createOpen} onOpenChange={setCreateOpen}>
        <DialogContent className="sm:max-w-md">
          <DialogHeader>
            <DialogTitle>Add webhook endpoint</DialogTitle>
            <DialogDescription>
              RelayAI will send a POST request to this URL when selected events occur.
            </DialogDescription>
          </DialogHeader>
          <form onSubmit={handleCreate} className="space-y-4">
            <div className="space-y-1.5">
              <Label htmlFor="ep-url">Endpoint URL</Label>
              <Input
                id="ep-url"
                type="url"
                placeholder="https://your-server.example.com/webhooks/relay"
                value={newUrl}
                onChange={(e) => setNewUrl(e.target.value)}
                required
              />
            </div>
            <div className="space-y-2">
              <Label>Events</Label>
              <div className="grid grid-cols-1 gap-1.5">
                {WEBHOOK_EVENTS.map((ev) => (
                  <label key={ev} className="flex items-center gap-2 text-sm cursor-pointer">
                    <input
                      type="checkbox"
                      className="rounded border-border"
                      checked={newEvents.includes(ev)}
                      onChange={() => toggleEvent(ev)}
                    />
                    <code className="text-xs">{ev}</code>
                  </label>
                ))}
              </div>
            </div>
            <DialogFooter>
              <Button type="button" variant="outline" onClick={() => setCreateOpen(false)}>Cancel</Button>
              <Button type="submit" disabled={createEp.isPending || !newUrl.trim()}>
                {createEp.isPending ? "Adding…" : "Add endpoint"}
              </Button>
            </DialogFooter>
          </form>
        </DialogContent>
      </Dialog>

      <AlertDialog open={Boolean(deleteId)} onOpenChange={(v) => !v && setDeleteId(null)}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>Remove this endpoint?</AlertDialogTitle>
            <AlertDialogDescription>
              RelayAI will stop sending events to this URL and cancel pending deliveries. Delivery history is kept for 30 days.
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>Cancel</AlertDialogCancel>
            <AlertDialogAction
              className="bg-destructive text-destructive-foreground hover:bg-destructive/90"
              onClick={handleDelete}
              disabled={deleteEp.isPending}
            >
              Remove
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  );
}
