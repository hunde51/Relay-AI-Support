import { createFileRoute } from "@tanstack/react-router";
import { useState } from "react";
import { Users, Plus, Trash2, Mail } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Badge } from "@/components/ui/badge";
import { Skeleton } from "@/components/ui/skeleton";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import {
  Dialog, DialogContent, DialogHeader, DialogTitle, DialogFooter, DialogDescription,
} from "@/components/ui/dialog";
import {
  AlertDialog, AlertDialogAction, AlertDialogCancel, AlertDialogContent,
  AlertDialogDescription, AlertDialogFooter, AlertDialogHeader, AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { toast } from "sonner";
import { useTeamMembers, useInvitations, useCreateInvitation, useRevokeInvitation } from "@/lib/queries";
import { getApiErrorMessage } from "@/lib/api/client";
import { EmptyState } from "@/components/shared/EmptyState";

export const Route = createFileRoute("/_app/team")({
  head: () => ({
    meta: [
      { title: "Team — RelayAI" },
      { name: "description", content: "Manage developers and invitations for your company." },
    ],
  }),
  component: TeamPage,
});

// Exactly three company roles (backend: app/core/rbac.py::CompanyRole).
const ROLE_LABELS: Record<string, string> = {
  admin: "Admin",
  developer: "Developer",
  viewer: "Viewer",
};

function RoleBadge({ role }: { role: string }) {
  const label = ROLE_LABELS[role] ?? role;
  const cls =
    role === "admin"
      ? "border-primary/50 text-primary"
      : "border-border text-muted-foreground";
  return <Badge variant="outline" className={`text-[10px] ${cls}`}>{label}</Badge>;
}

function StatusBadge({ status }: { status: string }) {
  if (status === "pending")
    return <Badge variant="outline" className="text-[10px] border-amber-400 text-amber-600">pending</Badge>;
  if (status === "accepted")
    return <Badge variant="outline" className="text-[10px] border-green-500 text-green-600">accepted</Badge>;
  return <Badge variant="secondary" className="text-[10px]">{status}</Badge>;
}

function TeamPage() {
  const { data: members = [], isLoading: membersLoading } = useTeamMembers();
  const { data: invitations = [], isLoading: invLoading } = useInvitations();
  const createInvite = useCreateInvitation();
  const revokeInvite = useRevokeInvitation();

  const [inviteOpen, setInviteOpen] = useState(false);
  const [revokeId, setRevokeId] = useState<string | null>(null);
  const [email, setEmail] = useState("");
  const [role, setRole] = useState("developer");
  const [inviteError, setInviteError] = useState<string | null>(null);

  async function handleInvite(e: React.FormEvent) {
    e.preventDefault();
    if (!email.trim()) return;
    setInviteError(null);
    try {
      await createInvite.mutateAsync({ email: email.trim(), role });
      toast.success(`Invitation sent to ${email.trim()}`);
      setInviteOpen(false);
      setEmail("");
      setRole("developer");
    } catch (err) {
      setInviteError(getApiErrorMessage(err));
    }
  }

  async function handleRevoke() {
    if (!revokeId) return;
    try {
      await revokeInvite.mutateAsync(revokeId);
      toast.success("Invitation revoked");
    } catch (err) {
      toast.error(getApiErrorMessage(err));
    } finally {
      setRevokeId(null);
    }
  }

  const pendingInvites = invitations.filter((i) => i.status === "pending");

  return (
    <div className="px-3 md:px-8 py-4 md:py-8 space-y-8 max-w-4xl mx-auto">
      <header className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
        <div>
          <h1 className="text-xl md:text-2xl font-semibold tracking-tight flex items-center gap-2">
            <Users className="h-5 w-5 text-muted-foreground" />
            Team
          </h1>
          <p className="text-sm text-muted-foreground mt-1">
            Manage developers who can access your RelayAI portal.
          </p>
        </div>
        <Button size="sm" onClick={() => setInviteOpen(true)}>
          <Plus className="h-4 w-4 mr-1.5" />
          Invite developer
        </Button>
      </header>

      {/* Members */}
      <section className="space-y-3">
        <h2 className="text-sm font-semibold">Members</h2>
        {membersLoading ? (
          <div className="space-y-2">
            {[1, 2, 3].map((i) => <Skeleton key={i} className="h-12 w-full rounded-lg" />)}
          </div>
        ) : members.length === 0 ? (
          <EmptyState
            icon={<Users className="h-5 w-5" />}
            title="No members yet"
            description="Invite your first developer to get started."
          />
        ) : (
          <div className="rounded-lg border border-border divide-y divide-border">
            {members.map((member) => (
              <div key={member.id} className="flex items-center gap-3 px-4 py-3">
                <div className="flex h-8 w-8 items-center justify-center rounded-full bg-gradient-to-br from-primary/30 to-primary/10 text-xs font-medium shrink-0">
                  {member.name.slice(0, 2).toUpperCase()}
                </div>
                <div className="flex-1 min-w-0">
                  <div className="text-sm font-medium truncate">{member.name}</div>
                  <div className="text-xs text-muted-foreground truncate">{member.email}</div>
                </div>
                <div className="flex items-center gap-2 shrink-0">
                  <RoleBadge role={member.role} />
                  {!member.is_active && (
                    <Badge variant="secondary" className="text-[10px]">inactive</Badge>
                  )}
                </div>
              </div>
            ))}
          </div>
        )}
      </section>

      {/* Pending invitations */}
      {(pendingInvites.length > 0 || invLoading) && (
        <section className="space-y-3">
          <h2 className="text-sm font-semibold">Pending invitations</h2>
          {invLoading ? (
            <Skeleton className="h-20 w-full rounded-lg" />
          ) : (
            <div className="rounded-lg border border-border divide-y divide-border">
              {pendingInvites.map((inv) => (
                <div key={inv.id} className="flex items-center gap-3 px-4 py-3">
                  <Mail className="h-4 w-4 text-muted-foreground shrink-0" />
                  <div className="flex-1 min-w-0">
                    <div className="text-sm truncate">{inv.email}</div>
                    <div className="text-xs text-muted-foreground">
                      Expires {new Date(inv.expires_at).toLocaleDateString()}
                    </div>
                  </div>
                  <div className="flex items-center gap-2 shrink-0">
                    <RoleBadge role={inv.role} />
                    <StatusBadge status={inv.status} />
                    <Button
                      size="icon"
                      variant="ghost"
                      className="h-7 w-7 text-muted-foreground hover:text-destructive"
                      onClick={() => setRevokeId(inv.id)}
                      title="Revoke invitation"
                    >
                      <Trash2 className="h-3.5 w-3.5" />
                    </Button>
                  </div>
                </div>
              ))}
            </div>
          )}
        </section>
      )}

      {/* Role guide */}
      <section className="rounded-xl border border-border bg-card p-4 md:p-5 space-y-3">
        <h2 className="text-sm font-semibold">Portal roles</h2>
        <div className="space-y-2 text-xs text-muted-foreground">
          <div><strong className="text-foreground">Admin</strong> — Full access: members, invitations, company settings, billing, AI approvals, closure requests.</div>
          <div><strong className="text-foreground">Developer</strong> — Manage API keys, integrations, webhooks, knowledge and tickets; run AI. Cannot manage members or company settings.</div>
          <div><strong className="text-foreground">Viewer</strong> — Read-only access to the portal.</div>
        </div>
        <p className="text-xs text-muted-foreground">
          Portal access does not give machine API access. Your backend uses API keys, not human portal accounts.
        </p>
      </section>

      {/* Invite dialog */}
      <Dialog open={inviteOpen} onOpenChange={setInviteOpen}>
        <DialogContent className="sm:max-w-sm">
          <DialogHeader>
            <DialogTitle>Invite a developer</DialogTitle>
            <DialogDescription>
              They'll receive an email with a link to join your company's RelayAI portal.
            </DialogDescription>
          </DialogHeader>
          <form onSubmit={handleInvite} className="space-y-4">
            <div className="space-y-1.5">
              <Label htmlFor="invite-email">Work email</Label>
              <Input
                id="invite-email"
                type="email"
                placeholder="dev@yourcompany.com"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                required
              />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="invite-role">Role</Label>
              <Select value={role} onValueChange={setRole}>
                <SelectTrigger id="invite-role">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="developer">Developer</SelectItem>
                  <SelectItem value="viewer">Viewer</SelectItem>
                  <SelectItem value="admin">Admin</SelectItem>
                </SelectContent>
              </Select>
            </div>
            {inviteError && (
              <p className="text-sm text-destructive">{inviteError}</p>
            )}
            <DialogFooter>
              <Button type="button" variant="outline" onClick={() => setInviteOpen(false)}>Cancel</Button>
              <Button type="submit" disabled={createInvite.isPending || !email.trim()}>
                {createInvite.isPending ? "Sending…" : "Send invite"}
              </Button>
            </DialogFooter>
          </form>
        </DialogContent>
      </Dialog>

      <AlertDialog open={Boolean(revokeId)} onOpenChange={(v) => !v && setRevokeId(null)}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>Revoke invitation?</AlertDialogTitle>
            <AlertDialogDescription>
              The invite link will no longer work. The recipient will need a new invitation to join.
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>Cancel</AlertDialogCancel>
            <AlertDialogAction
              className="bg-destructive text-destructive-foreground hover:bg-destructive/90"
              onClick={handleRevoke}
              disabled={revokeInvite.isPending}
            >
              Revoke
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  );
}
