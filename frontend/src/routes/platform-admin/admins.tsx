import { createFileRoute } from "@tanstack/react-router";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Users } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import {
  adminApi,
  getAdminErrorMessage,
  type PlatformAdminRow,
  type PlatformRole,
} from "@/lib/api/adminClient";
import { usePlatformMe } from "@/dashboards/admin/hooks/usePlatformMe";
import { ReasonDialog } from "@/dashboards/admin/components/ReasonDialog";

export const Route = createFileRoute("/platform-admin/admins")({
  head: () => ({ meta: [{ title: "Platform Admins — RelayAI Admin" }] }),
  component: AdminsPage,
});

const ROLES: PlatformRole[] = ["readonly", "support", "operator", "superadmin"];

type Pending =
  | { kind: "invite" }
  | { kind: "role"; admin: PlatformAdminRow }
  | { kind: "deactivate" | "reactivate" | "mfa"; admin: PlatformAdminRow };

/** Doc 20: superadmins manage platform admins. Granting superadmin goes through an approval. */
function AdminsPage() {
  const qc = useQueryClient();
  const { data: me } = usePlatformMe();
  const { data, isLoading } = useQuery({
    queryKey: ["platform", "admins"],
    queryFn: adminApi.admins,
  });
  const [pending, setPending] = useState<Pending | null>(null);
  const [email, setEmail] = useState("");
  const [name, setName] = useState("");
  const [role, setRole] = useState<PlatformRole>("support");

  function open(p: Pending) {
    setPending(p);
    if (p.kind === "invite") {
      setEmail("");
      setName("");
      setRole("support");
    }
    if (p.kind === "role") setRole(p.admin.role);
  }

  async function run(reason: string) {
    if (!pending) return;
    try {
      if (pending.kind === "invite") {
        const res = await adminApi.inviteAdmin(email.trim(), name.trim(), role, reason);
        toast.success(
          res.approval ? "Superadmin invitation sent for approval" : "Invitation emailed",
        );
      } else if (pending.kind === "role") {
        const res = await adminApi.changeAdminRole(pending.admin.id, role, reason);
        toast.success("approval" in res ? "Superadmin grant sent for approval" : "Role changed");
      } else if (pending.kind === "deactivate") {
        await adminApi.deactivateAdmin(pending.admin.id, reason);
        toast.success("Admin deactivated");
      } else if (pending.kind === "reactivate") {
        await adminApi.reactivateAdmin(pending.admin.id, reason);
        toast.success("Admin reactivated");
      } else {
        await adminApi.resetAdminMfa(pending.admin.id, reason);
        toast.success("Two-factor authentication reset");
      }
      setPending(null);
      qc.invalidateQueries({ queryKey: ["platform", "admins"] });
      qc.invalidateQueries({ queryKey: ["platform", "approvals"] });
    } catch (err) {
      toast.error(getAdminErrorMessage(err));
    }
  }

  const titles: Record<Pending["kind"], string> = {
    invite: "Invite a platform admin",
    role: "Change role",
    deactivate: "Deactivate admin",
    reactivate: "Reactivate admin",
    mfa: "Reset two-factor authentication",
  };

  return (
    <div className="px-4 md:px-8 py-6 space-y-6 max-w-5xl mx-auto">
      <header className="flex items-start justify-between gap-4">
        <div>
          <h1 className="text-xl md:text-2xl font-semibold tracking-tight flex items-center gap-2">
            <Users className="h-5 w-5 text-muted-foreground" />
            Platform admins
          </h1>
          <p className="text-sm text-muted-foreground mt-1">
            Roles: readonly, support, operator, superadmin. The last active superadmin can&apos;t be
            removed; nobody changes their own role.
          </p>
        </div>
        <Button size="sm" onClick={() => open({ kind: "invite" })}>
          Invite admin
        </Button>
      </header>

      {isLoading ? (
        <Skeleton className="h-40 w-full rounded-xl" />
      ) : (
        <div className="rounded-lg border border-border divide-y divide-border">
          {(data?.items ?? []).map((a) => (
            <div key={a.id} className="flex flex-wrap items-center gap-3 px-4 py-3 text-sm">
              <div className="min-w-0 flex-1">
                <div className="font-medium truncate">{a.name}</div>
                <div className="text-xs text-muted-foreground truncate">{a.email}</div>
              </div>
              <span className="rounded bg-muted px-1.5 py-0.5 text-xs capitalize">{a.role}</span>
              <span className="text-xs text-muted-foreground">
                {a.mfa_enabled ? "2FA on" : "2FA off"}
              </span>
              <span
                className={`text-xs ${a.is_active ? "text-green-700" : "text-muted-foreground"}`}
              >
                {a.is_active ? "active" : "deactivated"}
              </span>
              {a.id !== me?.admin_id && (
                <div className="flex gap-1">
                  <Button
                    size="sm"
                    variant="outline"
                    onClick={() => open({ kind: "role", admin: a })}
                  >
                    Role
                  </Button>
                  {a.is_active ? (
                    <Button
                      size="sm"
                      variant="outline"
                      onClick={() => open({ kind: "deactivate", admin: a })}
                    >
                      Deactivate
                    </Button>
                  ) : (
                    <Button
                      size="sm"
                      variant="outline"
                      onClick={() => open({ kind: "reactivate", admin: a })}
                    >
                      Reactivate
                    </Button>
                  )}
                  {a.mfa_enabled && (
                    <Button
                      size="sm"
                      variant="ghost"
                      onClick={() => open({ kind: "mfa", admin: a })}
                    >
                      Reset 2FA
                    </Button>
                  )}
                </div>
              )}
            </div>
          ))}
        </div>
      )}

      {(data?.invitations ?? []).length > 0 && (
        <section className="space-y-2">
          <h2 className="text-sm font-semibold">Open invitations</h2>
          <div className="rounded-lg border border-border divide-y divide-border">
            {data!.invitations.map((i) => (
              <div key={i.id} className="flex items-center gap-3 px-4 py-2 text-xs">
                <span className="flex-1 truncate">{i.email}</span>
                <span className="capitalize">{i.role}</span>
                <span className="text-muted-foreground">
                  expires {new Date(i.expires_at).toLocaleString()}
                </span>
              </div>
            ))}
          </div>
        </section>
      )}

      <ReasonDialog
        open={pending !== null}
        title={pending ? titles[pending.kind] : ""}
        description={
          pending && pending.kind !== "invite"
            ? `${pending.admin.name} (${pending.admin.email})`
            : undefined
        }
        confirmLabel={pending ? titles[pending.kind] : "Confirm"}
        destructive={pending?.kind === "deactivate" || pending?.kind === "mfa"}
        extraValid={pending?.kind !== "invite" || email.includes("@")}
        onConfirm={run}
        onClose={() => setPending(null)}
      >
        {pending?.kind === "invite" && (
          <>
            <div className="space-y-1.5">
              <Label>Email</Label>
              <Input type="email" value={email} onChange={(e) => setEmail(e.target.value)} />
            </div>
            <div className="space-y-1.5">
              <Label>Name</Label>
              <Input value={name} onChange={(e) => setName(e.target.value)} />
            </div>
          </>
        )}
        {(pending?.kind === "invite" || pending?.kind === "role") && (
          <div className="space-y-1.5">
            <Label>Role</Label>
            <Select value={role} onValueChange={(v) => setRole(v as PlatformRole)}>
              <SelectTrigger>
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {ROLES.map((r) => (
                  <SelectItem key={r} value={r} className="capitalize">
                    {r}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            {role === "superadmin" && (
              <p className="text-xs text-muted-foreground">
                Needs approval by another superadmin (or runs after 24 h if you are the only one).
              </p>
            )}
          </div>
        )}
      </ReasonDialog>
    </div>
  );
}
