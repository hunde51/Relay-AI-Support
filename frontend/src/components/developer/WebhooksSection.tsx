import { useState } from "react";
import { AlertTriangle, Copy, Pause, Play, Plus, RefreshCw, RotateCw, Trash2 } from "lucide-react";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import {
  getApiErrorMessage,
  type WebhookDelivery,
  type WebhookDeliveryStatus,
  type WebhookEndpoint,
  type WebhookEnvironment,
} from "@/lib/api/client";
import {
  useCreateWebhookEndpoint,
  useDeleteWebhookEndpoint,
  useRetryWebhookDelivery,
  useTestWebhookEndpoint,
  useWebhookDeliveries,
  useWebhookDelivery,
  useWebhookEndpointAction,
  useWebhookEndpoints,
  useWebhookEventCatalog,
} from "@/lib/queries";

const ENVIRONMENTS: { value: WebhookEnvironment; label: string }[] = [
  { value: "production", label: "Production events" },
  { value: "test", label: "Test events" },
  { value: "all", label: "All events" },
];

const DELIVERY_STATUSES: WebhookDeliveryStatus[] = [
  "pending",
  "delivering",
  "retrying",
  "delivered",
  "failed",
  "canceled",
];

const PAGE_SIZE = 10;

function statusColor(status: string): string {
  if (status === "delivered" || status === "active") return "text-success";
  if (status === "failed" || status === "disabled") return "text-destructive";
  if (status === "retrying" || status === "paused") return "text-warning";
  return "text-muted-foreground";
}

function when(value?: string | null): string {
  return value ? new Date(value).toLocaleString() : "—";
}

/** Settings → Webhooks (doc 17): endpoints, lifecycle actions and delivery history. */
export function WebhooksSection() {
  const { data: endpoints = [], isLoading } = useWebhookEndpoints();
  const { data: catalog } = useWebhookEventCatalog();
  const createEp = useCreateWebhookEndpoint();
  const deleteEp = useDeleteWebhookEndpoint();
  const testEp = useTestWebhookEndpoint();
  const action = useWebhookEndpointAction();

  const [url, setUrl] = useState("");
  const [description, setDescription] = useState("");
  const [environment, setEnvironment] = useState<WebhookEnvironment>("production");
  const [events, setEvents] = useState<string[]>(["ticket.created"]);
  const [error, setError] = useState<string | null>(null);
  const [secret, setSecret] = useState<{ title: string; value: string } | null>(null);
  const [toDelete, setToDelete] = useState<WebhookEndpoint | null>(null);

  const available = catalog?.events ?? [];
  const disabled = endpoints.filter((ep) => ep.status === "disabled");
  const onError = (err: unknown) => setError(getApiErrorMessage(err));

  const create = () => {
    setError(null);
    createEp.mutate(
      { url: url.trim(), events, environment, description: description.trim() || null },
      {
        onSuccess: (ep) => {
          setUrl("");
          setDescription("");
          setSecret({ title: "Endpoint created", value: ep.secret });
        },
        onError,
      },
    );
  };

  const run = (kind: "pause" | "resume" | "rotate", ep: WebhookEndpoint) => {
    setError(null);
    action.mutate(
      { kind, id: ep.id },
      {
        onSuccess: (res) => {
          if (kind === "rotate" && "secret" in res) {
            setSecret({ title: "New signing secret", value: (res as { secret: string }).secret });
          }
        },
        onError,
      },
    );
  };

  return (
    <>
      {disabled.length > 0 && (
        <div className="flex items-start gap-2 bg-destructive/10 px-5 py-3 text-xs text-destructive">
          <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
          <span>
            {disabled.length === 1 ? "One endpoint was" : `${disabled.length} endpoints were`}{" "}
            disabled after failing for 3 days. Fix the receiver, then resume it.
          </span>
        </div>
      )}
      <div className="flex flex-col gap-2 border-b border-border px-5 py-3">
        <input
          value={url}
          onChange={(e) => setUrl(e.target.value)}
          placeholder="https://example.com/webhooks/relayai"
          className="w-full rounded border border-border bg-background px-3 py-1.5 text-sm outline-none focus:border-primary"
        />
        <div className="flex flex-wrap gap-2">
          <input
            value={description}
            maxLength={200}
            onChange={(e) => setDescription(e.target.value)}
            placeholder="Description (optional)"
            className="min-w-0 flex-1 rounded border border-border bg-background px-3 py-1.5 text-xs outline-none focus:border-primary"
          />
          <select
            value={environment}
            onChange={(e) => setEnvironment(e.target.value as WebhookEnvironment)}
            className="rounded border border-border bg-background px-2 py-1.5 text-xs"
          >
            {ENVIRONMENTS.map((env) => (
              <option key={env.value} value={env.value}>
                {env.label}
              </option>
            ))}
          </select>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {available.map((ev) => (
            <label key={ev} className="flex cursor-pointer items-center gap-1 text-xs">
              <input
                type="checkbox"
                checked={events.includes(ev)}
                onChange={() =>
                  setEvents((prev) =>
                    prev.includes(ev) ? prev.filter((e) => e !== ev) : [...prev, ev],
                  )
                }
                className="accent-primary"
              />
              {ev}
            </label>
          ))}
        </div>
        {error && <p className="text-xs text-destructive">{error}</p>}
        <button
          onClick={create}
          disabled={createEp.isPending || !url.trim() || events.length === 0}
          className="inline-flex items-center gap-1 self-end rounded-lg bg-primary px-3 py-1.5 text-xs font-medium text-primary-foreground disabled:opacity-50"
        >
          <Plus className="h-3 w-3" /> Add endpoint
        </button>
      </div>

      {isLoading ? (
        <p className="px-5 py-4 text-xs text-muted-foreground">Loading…</p>
      ) : endpoints.length === 0 ? (
        <p className="px-5 py-4 text-xs text-muted-foreground">No webhook endpoints configured.</p>
      ) : (
        endpoints.map((ep) => (
          <EndpointRow
            key={ep.id}
            ep={ep}
            busy={action.isPending}
            onTest={() =>
              testEp.mutate(ep.id, {
                onError,
              })
            }
            onPause={() => run("pause", ep)}
            onResume={() => run("resume", ep)}
            onRotate={() => run("rotate", ep)}
            onDelete={() => setToDelete(ep)}
          />
        ))
      )}

      <DeliveryHistory endpoints={endpoints} eventTypes={[...available, "webhook.test"]} />

      <Dialog open={!!secret} onOpenChange={(open) => !open && setSecret(null)}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>{secret?.title}</DialogTitle>
            <DialogDescription>
              Copy the signing secret now. It is shown only once. After a rotation the previous
              secret keeps signing for 24 hours.
            </DialogDescription>
          </DialogHeader>
          <div className="flex items-center gap-2 rounded border border-border bg-muted px-3 py-2">
            <code className="min-w-0 flex-1 break-all text-xs">{secret?.value}</code>
            <button
              onClick={() => secret && navigator.clipboard.writeText(secret.value)}
              title="Copy secret"
              className="rounded p-1 text-muted-foreground hover:bg-accent hover:text-foreground"
            >
              <Copy className="h-3.5 w-3.5" />
            </button>
          </div>
        </DialogContent>
      </Dialog>

      <AlertDialog open={!!toDelete} onOpenChange={(open) => !open && setToDelete(null)}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>Delete this endpoint?</AlertDialogTitle>
            <AlertDialogDescription>
              {toDelete?.url} stops receiving events and its pending deliveries are canceled.
              Delivery history is kept for 30 days.
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>Cancel</AlertDialogCancel>
            <AlertDialogAction
              onClick={() => toDelete && deleteEp.mutate(toDelete.id, { onError })}
              className="bg-destructive text-destructive-foreground hover:bg-destructive/90"
            >
              Delete
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </>
  );
}

function EndpointRow({
  ep,
  busy,
  onTest,
  onPause,
  onResume,
  onRotate,
  onDelete,
}: {
  ep: WebhookEndpoint;
  busy: boolean;
  onTest: () => void;
  onPause: () => void;
  onResume: () => void;
  onRotate: () => void;
  onDelete: () => void;
}) {
  const status = ep.status ?? (ep.is_active ? "active" : "paused");
  const iconButton = "rounded p-1 text-muted-foreground hover:bg-accent hover:text-foreground";
  return (
    <div className="flex items-center justify-between gap-4 px-5 py-3 text-sm">
      <div className="min-w-0">
        <div className="truncate font-mono text-xs">{ep.url}</div>
        {ep.description && (
          <div className="truncate text-xs text-muted-foreground">{ep.description}</div>
        )}
        <div className="text-xs text-muted-foreground">
          <span className={statusColor(status)}>{status}</span> · {ep.environment ?? "all"} ·{" "}
          {ep.events.length} event{ep.events.length !== 1 ? "s" : ""}
          {ep.consecutive_failures ? ` · ${ep.consecutive_failures} failures in a row` : ""}
          {ep.last_success_at ? ` · last success ${when(ep.last_success_at)}` : ""}
        </div>
      </div>
      <div className="flex shrink-0 items-center gap-1">
        {status === "active" && (
          <button onClick={onTest} title="Send test event" className={`${iconButton} text-xs`}>
            Test
          </button>
        )}
        {status === "active" ? (
          <button onClick={onPause} disabled={busy} title="Pause" className={iconButton}>
            <Pause className="h-3.5 w-3.5" />
          </button>
        ) : (
          <button onClick={onResume} disabled={busy} title="Resume" className={iconButton}>
            <Play className="h-3.5 w-3.5" />
          </button>
        )}
        <button
          onClick={onRotate}
          disabled={busy}
          title="Rotate signing secret"
          className={iconButton}
        >
          <RotateCw className="h-3.5 w-3.5" />
        </button>
        <button
          onClick={onDelete}
          title="Delete endpoint"
          className="rounded p-1 text-destructive/70 hover:bg-destructive/10 hover:text-destructive"
        >
          <Trash2 className="h-3.5 w-3.5" />
        </button>
      </div>
    </div>
  );
}

function DeliveryHistory({
  endpoints,
  eventTypes,
}: {
  endpoints: WebhookEndpoint[];
  eventTypes: string[];
}) {
  const [page, setPage] = useState(1);
  const [endpointId, setEndpointId] = useState("");
  const [status, setStatus] = useState<WebhookDeliveryStatus | "">("");
  const [eventType, setEventType] = useState("");
  const [openId, setOpenId] = useState<string | null>(null);
  const { data, isFetching, refetch } = useWebhookDeliveries({
    page,
    page_size: PAGE_SIZE,
    endpoint_id: endpointId || undefined,
    status: status || undefined,
    event_type: eventType || undefined,
  });
  const select = "rounded border border-border bg-background px-2 py-1 text-xs";
  const reset = () => setPage(1);

  return (
    <div className="border-t border-border">
      <div className="flex flex-wrap items-center gap-2 px-5 py-2">
        <span className="mr-auto text-xs font-semibold uppercase tracking-wider text-muted-foreground">
          Deliveries {data ? `(${data.total})` : ""}
        </span>
        <select
          value={endpointId}
          onChange={(e) => {
            setEndpointId(e.target.value);
            reset();
          }}
          className={select}
        >
          <option value="">All endpoints</option>
          {endpoints.map((ep) => (
            <option key={ep.id} value={ep.id}>
              {ep.url}
            </option>
          ))}
        </select>
        <select
          value={status}
          onChange={(e) => {
            setStatus(e.target.value as WebhookDeliveryStatus | "");
            reset();
          }}
          className={select}
        >
          <option value="">Any status</option>
          {DELIVERY_STATUSES.map((s) => (
            <option key={s} value={s}>
              {s}
            </option>
          ))}
        </select>
        <select
          value={eventType}
          onChange={(e) => {
            setEventType(e.target.value);
            reset();
          }}
          className={select}
        >
          <option value="">Any event</option>
          {eventTypes.map((ev) => (
            <option key={ev} value={ev}>
              {ev}
            </option>
          ))}
        </select>
        <button
          onClick={() => refetch()}
          title="Refresh"
          className="rounded p-1 text-muted-foreground hover:bg-accent hover:text-foreground"
        >
          <RefreshCw className={`h-3.5 w-3.5 ${isFetching ? "animate-spin" : ""}`} />
        </button>
      </div>
      {data && data.items.length === 0 && (
        <p className="px-5 pb-3 text-xs text-muted-foreground">No deliveries.</p>
      )}
      {data?.items.map((d) => (
        <DeliveryRow
          key={d.id}
          delivery={d}
          open={openId === d.id}
          onToggle={() => setOpenId(openId === d.id ? null : d.id)}
        />
      ))}
      {data && data.pages > 1 && (
        <div className="flex items-center justify-end gap-2 px-5 py-2 text-xs">
          <button
            disabled={page <= 1}
            onClick={() => setPage((p) => p - 1)}
            className="rounded border border-border px-2 py-0.5 disabled:opacity-50"
          >
            Previous
          </button>
          <span className="text-muted-foreground">
            Page {data.page} of {data.pages}
          </span>
          <button
            disabled={page >= data.pages}
            onClick={() => setPage((p) => p + 1)}
            className="rounded border border-border px-2 py-0.5 disabled:opacity-50"
          >
            Next
          </button>
        </div>
      )}
    </div>
  );
}

function DeliveryRow({
  delivery,
  open,
  onToggle,
}: {
  delivery: WebhookDelivery;
  open: boolean;
  onToggle: () => void;
}) {
  const retry = useRetryWebhookDelivery();
  const { data: detail } = useWebhookDelivery(open ? delivery.id : null);
  const canRetry = delivery.status === "failed" || delivery.status === "canceled";
  return (
    <div className="px-5 py-2 text-xs">
      <div className="flex items-center justify-between gap-4">
        <button onClick={onToggle} className="flex min-w-0 items-center gap-2 text-left">
          <span
            className={`h-1.5 w-1.5 shrink-0 rounded-full ${statusColor(delivery.status).replace("text-", "bg-")}`}
          />
          <span className="font-mono">{delivery.event_type}</span>
          <span className="truncate text-muted-foreground">{when(delivery.created_at)}</span>
        </button>
        <div className="flex shrink-0 items-center gap-3 text-muted-foreground">
          <span className={statusColor(delivery.status)}>{delivery.status}</span>
          {delivery.error_code && <span>{delivery.error_code}</span>}
          <span>
            {delivery.attempts} attempt{delivery.attempts !== 1 ? "s" : ""}
          </span>
          {canRetry && (
            <button
              onClick={() => retry.mutate(delivery.id)}
              disabled={retry.isPending}
              className="rounded border border-border px-2 py-0.5 hover:bg-accent disabled:opacity-50"
            >
              Retry
            </button>
          )}
        </div>
      </div>
      {retry.isError && <p className="mt-1 text-destructive">{getApiErrorMessage(retry.error)}</p>}
      {open && detail && (
        <div className="mt-2 space-y-2 rounded border border-border bg-muted/40 p-3">
          <div className="text-muted-foreground">
            Event {detail.event_id} · delivery {detail.id}
            {detail.next_attempt_at ? ` · next attempt ${when(detail.next_attempt_at)}` : ""}
          </div>
          <table className="w-full text-left">
            <thead className="text-muted-foreground">
              <tr>
                <th className="font-medium">#</th>
                <th className="font-medium">Started</th>
                <th className="font-medium">Status</th>
                <th className="font-medium">Error</th>
                <th className="font-medium">Duration</th>
              </tr>
            </thead>
            <tbody>
              {detail.attempt_history.map((a) => (
                <tr key={a.attempt}>
                  <td>{a.attempt}</td>
                  <td>{when(a.started_at)}</td>
                  <td>{a.response_status ?? "—"}</td>
                  <td>{a.error_code ?? "—"}</td>
                  <td>{a.duration_ms != null ? `${a.duration_ms} ms` : "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <pre className="max-h-48 overflow-auto whitespace-pre-wrap break-all rounded bg-background p-2 font-mono">
            {JSON.stringify(detail.payload, null, 2)}
          </pre>
        </div>
      )}
    </div>
  );
}
