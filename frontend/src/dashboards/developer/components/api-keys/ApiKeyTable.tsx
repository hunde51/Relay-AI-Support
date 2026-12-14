import { useState } from "react";
import { MoreHorizontal, RefreshCw, Trash2 } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu, DropdownMenuContent, DropdownMenuItem,
  DropdownMenuSeparator, DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import {
  AlertDialog, AlertDialogAction, AlertDialogCancel, AlertDialogContent,
  AlertDialogDescription, AlertDialogFooter, AlertDialogHeader, AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Skeleton } from "@/components/ui/skeleton";
import { toast } from "sonner";
import { useRevokeApiKey, useRotateApiKey } from "@/lib/queries";
import { getApiErrorMessage, type ApiKey, type ApiKeyStatus, type ApiKeyWithSecret } from "@/lib/api/client";
import { EmptyState } from "@/components/shared/EmptyState";

function formatDate(iso: string | null) {
  if (!iso) return "—";
  return new Date(iso).toLocaleDateString(undefined, { year: "numeric", month: "short", day: "numeric" });
}

function EnvBadge({ env }: { env: string }) {
  if (env === "test")
    return <Badge variant="outline" className="text-[10px] border-amber-400 text-amber-600">test</Badge>;
  return <Badge variant="outline" className="text-[10px] border-green-500 text-green-600">production</Badge>;
}

function keyStatus(key: ApiKey): ApiKeyStatus {
  if (key.status) return key.status;
  // Older API responses without `status`: never show an expired key as active.
  if (key.revoked_at) return "revoked";
  if (key.expires_at && new Date(key.expires_at) <= new Date()) return "expired";
  return key.is_active ? "active" : "revoked";
}

function StatusBadge({ status, until }: { status: ApiKeyStatus; until: string | null | undefined }) {
  switch (status) {
    case "active":
      return <Badge variant="outline" className="text-[10px] border-green-500 text-green-600">active</Badge>;
    case "rotation_pending":
      return (
        <Badge variant="outline" className="text-[10px] border-amber-400 text-amber-600" title={until ? `Valid until ${new Date(until).toLocaleString()}` : undefined}>
          rotating{until ? ` · until ${formatDate(until)}` : ""}
        </Badge>
      );
    case "rotated":
      return <Badge variant="secondary" className="text-[10px]">rotated</Badge>;
    case "expired":
      return <Badge variant="secondary" className="text-[10px]">expired</Badge>;
    default:
      return <Badge variant="destructive" className="text-[10px]">revoked</Badge>;
  }
}

interface ApiKeyTableProps {
  keys: ApiKey[];
  loading: boolean;
  onRevealRotated: (key: string, name: string) => void;
}

export function ApiKeyTable({ keys: apiKeys, loading, onRevealRotated }: ApiKeyTableProps) {
  const [confirmRevokeId, setConfirmRevokeId] = useState<string | null>(null);
  const revoke = useRevokeApiKey();
  const rotate = useRotateApiKey();

  async function handleRevoke() {
    if (!confirmRevokeId) return;
    try {
      await revoke.mutateAsync(confirmRevokeId);
      toast.success("API key revoked");
    } catch (err) {
      toast.error(getApiErrorMessage(err));
    } finally {
      setConfirmRevokeId(null);
    }
  }

  async function handleRotate(id: string) {
    try {
      const result = await rotate.mutateAsync(id) as ApiKeyWithSecret;
      onRevealRotated(result.key, result.name);
      toast.success(
        result.environment === "test"
          ? "Key rotated: the old test key stopped working. Save the new secret."
          : "Key rotated: the old key keeps working for up to 24 hours. Save the new secret.",
      );
    } catch (err) {
      toast.error(getApiErrorMessage(err));
    }
  }

  if (loading) {
    return (
      <div className="space-y-2">
        {[1, 2, 3].map((i) => (
          <Skeleton key={i} className="h-14 w-full rounded-lg" />
        ))}
      </div>
    );
  }

  if (apiKeys.length === 0) {
    return (
      <EmptyState
        title="No API keys yet"
        description="Create your first key to start authenticating API requests."
      />
    );
  }

  return (
    <>
      <div className="rounded-lg border border-border overflow-hidden">
        <table className="w-full text-sm">
          <thead>
            <tr className="border-b border-border bg-muted/40">
              <th className="text-left px-4 py-2.5 font-medium text-muted-foreground text-xs">Name</th>
              <th className="text-left px-4 py-2.5 font-medium text-muted-foreground text-xs hidden sm:table-cell">Prefix</th>
              <th className="text-left px-4 py-2.5 font-medium text-muted-foreground text-xs hidden md:table-cell">Scopes</th>
              <th className="text-left px-4 py-2.5 font-medium text-muted-foreground text-xs hidden lg:table-cell">Env</th>
              <th className="text-left px-4 py-2.5 font-medium text-muted-foreground text-xs hidden xl:table-cell">Last used</th>
              <th className="text-left px-4 py-2.5 font-medium text-muted-foreground text-xs hidden xl:table-cell">Expires</th>
              <th className="text-left px-4 py-2.5 font-medium text-muted-foreground text-xs">Status</th>
              <th className="text-right px-4 py-2.5 font-medium text-muted-foreground text-xs">Actions</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-border">
            {apiKeys.map((key) => {
              const status = keyStatus(key);
              const canRotate = status === "active";
              const canRevoke = status === "active" || status === "rotation_pending";
              return (
                <tr key={key.id} className="hover:bg-accent/30 transition-colors">
                  <td className="px-4 py-3">
                    <div className="font-medium truncate max-w-[140px]">{key.name}</div>
                    {key.description && (
                      <div className="text-xs text-muted-foreground truncate max-w-[140px]">{key.description}</div>
                    )}
                  </td>
                  <td className="px-4 py-3 hidden sm:table-cell">
                    <code className="text-xs bg-muted rounded px-1.5 py-0.5">{key.masked_key ?? `${key.key_prefix}…`}</code>
                  </td>
                  <td className="px-4 py-3 hidden md:table-cell">
                    <div className="flex flex-wrap gap-1 max-w-[200px]">
                      {(key.scopes ?? []).slice(0, 3).map((s) => (
                        <code key={s} className="text-[10px] bg-muted rounded px-1 py-0.5">{s}</code>
                      ))}
                      {(key.scopes ?? []).length > 3 && (
                        <span className="text-[10px] text-muted-foreground">+{key.scopes.length - 3}</span>
                      )}
                    </div>
                  </td>
                  <td className="px-4 py-3 hidden lg:table-cell">
                    <EnvBadge env={key.environment ?? "production"} />
                  </td>
                  <td className="px-4 py-3 text-xs text-muted-foreground hidden xl:table-cell">
                    {formatDate(key.last_used_at)}
                  </td>
                  <td className="px-4 py-3 text-xs text-muted-foreground hidden xl:table-cell">
                    {formatDate(key.expires_at)}
                  </td>
                  <td className="px-4 py-3">
                    <StatusBadge status={status} until={key.rotation_deadline} />
                  </td>
                  <td className="px-4 py-3 text-right">
                    <DropdownMenu>
                      <DropdownMenuTrigger asChild>
                        <Button size="icon" variant="ghost" className="h-7 w-7" disabled={!canRotate && !canRevoke}>
                          <MoreHorizontal className="h-4 w-4" />
                          <span className="sr-only">Key actions</span>
                        </Button>
                      </DropdownMenuTrigger>
                      <DropdownMenuContent align="end">
                        <DropdownMenuItem
                          onClick={() => handleRotate(key.id)}
                          disabled={rotate.isPending || !canRotate}
                        >
                          <RefreshCw className="h-3.5 w-3.5 mr-2" />
                          Rotate
                        </DropdownMenuItem>
                        <DropdownMenuSeparator />
                        <DropdownMenuItem
                          className="text-destructive focus:text-destructive"
                          onClick={() => setConfirmRevokeId(key.id)}
                          disabled={!canRevoke}
                        >
                          <Trash2 className="h-3.5 w-3.5 mr-2" />
                          Revoke
                        </DropdownMenuItem>
                      </DropdownMenuContent>
                    </DropdownMenu>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>

      <AlertDialog open={Boolean(confirmRevokeId)} onOpenChange={(v) => !v && setConfirmRevokeId(null)}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>Revoke this API key?</AlertDialogTitle>
            <AlertDialogDescription>
              This action is immediate and permanent. Any integrations using this key will stop working.
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>Cancel</AlertDialogCancel>
            <AlertDialogAction
              className="bg-destructive text-destructive-foreground hover:bg-destructive/90"
              onClick={handleRevoke}
              disabled={revoke.isPending}
            >
              {revoke.isPending ? "Revoking…" : "Revoke key"}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </>
  );
}
