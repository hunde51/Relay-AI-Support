import { createFileRoute } from "@tanstack/react-router";
import { useEffect, useState } from "react";
import {
  Users,
  Plus,
  Mail,
  Crown,
  MoreHorizontal,
  RefreshCw,
  Link2,
  Ban,
  Search,
  ChevronLeft,
  ChevronRight,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Badge } from "@/components/ui/badge";
import { Checkbox } from "@/components/ui/checkbox";
import { Skeleton } from "@/components/ui/skeleton";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
  DialogFooter,
  DialogDescription,
} from "@/components/ui/dialog";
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
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { toast } from "sonner";
import {
  useTeamMembers,
  useInvitations,
  useCreateInvitation,
  useRevokeInvitation,
  useResendInvitation,
  useInvitationLink,
  useMemberAction,
  useCurrentOrganization,
  usePlanSettings,
  type MemberAction,
} from "@/lib/queries";
import {
  getApiErrorMessage,
  type Invitation,
  type MemberListParams,
  type TeamMember,
} from "@/lib/api/client";
import { useAuth } from "@/lib/auth";
import { EmptyState } from "@/components/shared/EmptyState";

export const Route = createFileRoute("/_app/team")({
  head: () => ({
    meta: [
      { title: "Team — RelayAI" },
      { name: "description", content: "Manage members and invitations for your company." },
    ],
  }),
  component: TeamPage,
});

// Exactly three company roles (backend: app/core/rbac.py::CompanyRole). Owner is not a role.
const ROLES: { value: string; label: string; description: string }[] = [
  {
    value: "admin",
    label: "Admin",
    description:
      "Members, invitations, company settings, AI approvals. Only the owner can grant or remove admin rights.",
  },
  {
    value: "developer",
    label: "Developer",
    description: "API keys, integrations, webhooks, knowledge and tickets; runs AI.",
  },
  { value: "viewer", label: "Viewer", description: "Read-only access to the portal." },
];
const ROLE_LABELS: Record<string, string> = Object.fromEntries(
  ROLES.map((r) => [r.value, r.label]),
);

const EMAIL_STATUS: Record<string, { label: string; cls: string; hint: string }> = {
  sent: { label: "email sent", cls: "border-green-500 text-green-600", hint: "" },
  pending_send: { label: "sending", cls: "border-border text-muted-foreground", hint: "" },
  failed: {
    label: "email failed",
    cls: "border-destructive text-destructive",
    hint: "The email could not be sent. Resend it or copy the link.",
  },
  not_configured: {
    label: "email not sent",
    cls: "border-amber-400 text-amber-600",
    hint: "Email delivery isn't configured on this server. Copy the link and send it yourself.",
  },
};

function RoleBadge({ role }: { role: string }) {
  const cls =
    role === "admin" ? "border-primary/50 text-primary" : "border-border text-muted-foreground";
  return (
    <Badge variant="outline" className={`text-[10px] ${cls}`}>
      {ROLE_LABELS[role] ?? role}
    </Badge>
  );
}

function InvitationStatusBadge({ status }: { status: string }) {
  if (status === "pending")
    return (
      <Badge variant="outline" className="text-[10px] border-amber-400 text-amber-600">
        pending
      </Badge>
    );
  if (status === "accepted")
    return (
      <Badge variant="outline" className="text-[10px] border-green-500 text-green-600">
        accepted
      </Badge>
    );
  return (
    <Badge variant="secondary" className="text-[10px]">
      {status}
    </Badge>
  );
}

function formatDate(value: string | null) {
  return value ? new Date(value).toLocaleDateString() : "never";
}

type Confirm =
  | { kind: "deactivate"; member: TeamMember }
  | { kind: "remove"; member: TeamMember }
  | { kind: "reactivate"; member: TeamMember }
  | { kind: "role"; member: TeamMember; role: string }
  | { kind: "revoke"; invitation: Invitation };

function TeamPage() {
  const { userId } = useAuth();
  const { data: org } = useCurrentOrganization();
  const { data: plan } = usePlanSettings();
  const isOwner = Boolean(org?.is_owner);

  // Members: server-side pagination, filters and sort.
  const [searchInput, setSearchInput] = useState("");
  const [params, setParams] = useState<MemberListParams>({
    page: 1,
    page_size: 25,
    status: "all",
    sort: "created_at_asc",
  });
  useEffect(() => {
    const t = setTimeout(
      () =>
        setParams((p) => ({
          ...p,
          page: 1,
          search: searchInput.trim().slice(0, 200) || undefined,
        })),
      300,
    );
    return () => clearTimeout(t);
  }, [searchInput]);
  const {
    data: memberPage,
    isLoading: membersLoading,
    error: membersError,
  } = useTeamMembers(params);
  const members = memberPage?.items ?? [];

  // Invitations
  const [invStatus, setInvStatus] = useState("pending");
  const [invPage, setInvPage] = useState(1);
  const invStatuses =
    invStatus === "all" ? ["pending", "expired", "revoked", "accepted"] : [invStatus];
  const { data: invData, isLoading: invLoading } = useInvitations({
    page: invPage,
    page_size: 25,
    status: invStatuses,
  });
  const invitations = invData?.items ?? [];

  const createInvite = useCreateInvitation();
  const revokeInvite = useRevokeInvitation();
  const resendInvite = useResendInvitation();
  const linkInvite = useInvitationLink();
  const memberAction = useMemberAction();

  const [inviteOpen, setInviteOpen] = useState(false);
  const [email, setEmail] = useState("");
  const [role, setRole] = useState("developer");
  const [inviteError, setInviteError] = useState<string | null>(null);
  const [confirm, setConfirm] = useState<Confirm | null>(null);
  const [requireReset, setRequireReset] = useState(false);
  const [copiedLink, setCopiedLink] = useState<{ email: string; url: string } | null>(null);

  const seats = plan?.seats;
  const seatsFull = Boolean(seats && seats.limit !== null && seats.used >= seats.limit);

  async function handleInvite(e: React.FormEvent) {
    e.preventDefault();
    if (!email.trim()) return;
    setInviteError(null);
    try {
      const inv = await createInvite.mutateAsync({ email: email.trim(), role });
      if (inv.email_status === "sent") toast.success(`Invitation sent to ${inv.email}`);
      else toast.warning(EMAIL_STATUS[inv.email_status]?.hint || "Invitation created.");
      setInviteOpen(false);
      setEmail("");
      setRole("developer");
    } catch (err) {
      setInviteError(getApiErrorMessage(err));
    }
  }

  async function handleResend(inv: Invitation) {
    try {
      const res = await resendInvite.mutateAsync(inv.id);
      if (res.email_status === "sent") toast.success(`Invitation sent again to ${res.email}`);
      else
        toast.warning(
          `${EMAIL_STATUS[res.email_status]?.hint ?? "The email was not sent."} The previous link still works.`,
        );
    } catch (err) {
      toast.error(getApiErrorMessage(err));
    }
  }

  async function handleCopyLink(inv: Invitation) {
    try {
      const res = await linkInvite.mutateAsync(inv.id);
      setCopiedLink({ email: inv.email, url: res.url });
      await navigator.clipboard?.writeText(res.url).catch(() => undefined);
    } catch (err) {
      toast.error(getApiErrorMessage(err));
    }
  }

  async function runConfirm() {
    if (!confirm) return;
    try {
      if (confirm.kind === "revoke") {
        await revokeInvite.mutateAsync(confirm.invitation.id);
        toast.success("Invitation revoked");
      } else {
        const action: MemberAction =
          confirm.kind === "role"
            ? { kind: "role", id: confirm.member.id, role: confirm.role }
            : confirm.kind === "reactivate"
              ? { kind: "reactivate", id: confirm.member.id, requirePasswordReset: requireReset }
              : { kind: confirm.kind, id: confirm.member.id };
        const res = await memberAction.mutateAsync(action);
        const done = {
          role: "Role updated",
          deactivate: "Member deactivated",
          remove: "Member removed",
          reactivate: res.notification_email_sent
            ? "Member reactivated and notified by email"
            : "Member reactivated (the notification email could not be sent)",
        }[confirm.kind];
        toast.success(done);
        if (res.api_keys_created_by_member?.length) {
          toast.info(
            `${res.api_keys_created_by_member.length} API key(s) created by this member keep working. Review them in Settings → API keys.`,
          );
        }
      }
    } catch (err) {
      toast.error(getApiErrorMessage(err));
    } finally {
      setConfirm(null);
      setRequireReset(false);
    }
  }

  /** What the current user may do to a member (the server enforces the same rules). */
  function allowed(m: TeamMember) {
    const self = m.id === userId;
    const canTouch = !m.is_owner && (m.role !== "admin" || isOwner);
    return {
      changeRole: !m.is_owner && (isOwner || m.role !== "admin" || self),
      grantAdmin: isOwner && m.role !== "admin" && m.status === "active",
      deactivate: canTouch && !self && m.status === "active",
      reactivate: canTouch && m.status === "deactivated",
      remove: canTouch && !self,
    };
  }

  return (
    <div className="px-3 md:px-8 py-4 md:py-8 space-y-8 max-w-5xl mx-auto">
      <header className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
        <div>
          <h1 className="text-xl md:text-2xl font-semibold tracking-tight flex items-center gap-2">
            <Users className="h-5 w-5 text-muted-foreground" />
            Team
          </h1>
          <p className="text-sm text-muted-foreground mt-1">
            Members and invitations of your company's RelayAI portal.
            {seats && (
              <span className={`ml-1 ${seatsFull ? "text-destructive" : ""}`}>
                Seats: {seats.used} / {seats.limit ?? "unlimited"} ({seats.members} members,{" "}
                {seats.pending_invitations} pending invitations).
              </span>
            )}
          </p>
        </div>
        <Button
          size="sm"
          onClick={() => {
            setInviteError(null);
            setInviteOpen(true);
          }}
          disabled={seatsFull}
          title={seatsFull ? "All seats are in use" : undefined}
        >
          <Plus className="h-4 w-4 mr-1.5" />
          Invite member
        </Button>
      </header>

      {/* Members */}
      <section className="space-y-3">
        <div className="flex flex-col md:flex-row md:items-center gap-2">
          <h2 className="text-sm font-semibold flex-1">Members</h2>
          <div className="relative">
            <Search className="h-3.5 w-3.5 absolute left-2.5 top-2.5 text-muted-foreground" />
            <Input
              value={searchInput}
              onChange={(e) => setSearchInput(e.target.value)}
              placeholder="Search name or email"
              maxLength={200}
              className="h-8 w-full md:w-56 pl-8 text-xs"
            />
          </div>
          <Select
            value={params.status ?? "all"}
            onValueChange={(v) =>
              setParams((p) => ({ ...p, page: 1, status: v as MemberListParams["status"] }))
            }
          >
            <SelectTrigger className="h-8 w-full md:w-36 text-xs">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="all">All statuses</SelectItem>
              <SelectItem value="active">Active</SelectItem>
              <SelectItem value="deactivated">Deactivated</SelectItem>
            </SelectContent>
          </Select>
          <Select
            value={params.role ?? "any"}
            onValueChange={(v) =>
              setParams((p) => ({ ...p, page: 1, role: v === "any" ? undefined : v }))
            }
          >
            <SelectTrigger className="h-8 w-full md:w-32 text-xs">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="any">All roles</SelectItem>
              {ROLES.map((r) => (
                <SelectItem key={r.value} value={r.value}>
                  {r.label}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          <Select
            value={params.sort ?? "created_at_asc"}
            onValueChange={(v) => setParams((p) => ({ ...p, sort: v as MemberListParams["sort"] }))}
          >
            <SelectTrigger className="h-8 w-full md:w-32 text-xs">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="created_at_asc">Oldest first</SelectItem>
              <SelectItem value="name_asc">Name A–Z</SelectItem>
            </SelectContent>
          </Select>
        </div>

        {membersLoading ? (
          <div className="space-y-2">
            {[1, 2, 3].map((i) => (
              <Skeleton key={i} className="h-12 w-full rounded-lg" />
            ))}
          </div>
        ) : membersError ? (
          <p className="text-sm text-destructive">{getApiErrorMessage(membersError)}</p>
        ) : members.length === 0 ? (
          <EmptyState
            icon={<Users className="h-5 w-5" />}
            title="No members match"
            description="Change the filters or invite someone."
          />
        ) : (
          <div className="rounded-lg border border-border divide-y divide-border">
            {members.map((m) => {
              const can = allowed(m);
              const anyAction = can.changeRole || can.deactivate || can.reactivate || can.remove;
              return (
                <div key={m.id} className="flex items-center gap-3 px-4 py-3">
                  <div className="flex h-8 w-8 items-center justify-center rounded-full bg-gradient-to-br from-primary/30 to-primary/10 text-xs font-medium shrink-0">
                    {m.name.slice(0, 2).toUpperCase()}
                  </div>
                  <div className="flex-1 min-w-0">
                    <div className="text-sm font-medium truncate flex items-center gap-1.5">
                      {m.name}
                      {m.id === userId && (
                        <span className="text-xs text-muted-foreground">(you)</span>
                      )}
                    </div>
                    <div className="text-xs text-muted-foreground truncate">
                      {m.email} · last sign-in {formatDate(m.last_login_at)}
                    </div>
                  </div>
                  <div className="flex items-center gap-2 shrink-0">
                    {m.is_owner && (
                      <Badge
                        variant="outline"
                        className="text-[10px] border-amber-500 text-amber-600 gap-1"
                      >
                        <Crown className="h-3 w-3" /> Owner
                      </Badge>
                    )}
                    <RoleBadge role={m.role} />
                    {m.status === "deactivated" && (
                      <Badge variant="secondary" className="text-[10px]">
                        deactivated
                      </Badge>
                    )}
                    {anyAction && (
                      <DropdownMenu>
                        <DropdownMenuTrigger asChild>
                          <Button
                            size="icon"
                            variant="ghost"
                            className="h-7 w-7"
                            title="Member actions"
                          >
                            <MoreHorizontal className="h-4 w-4" />
                          </Button>
                        </DropdownMenuTrigger>
                        <DropdownMenuContent align="end">
                          {can.changeRole && (
                            <>
                              <DropdownMenuLabel className="text-xs">Change role</DropdownMenuLabel>
                              {ROLES.filter(
                                (r) =>
                                  r.value !== m.role && (r.value !== "admin" || can.grantAdmin),
                              ).map((r) => (
                                <DropdownMenuItem
                                  key={r.value}
                                  onClick={() =>
                                    setConfirm({ kind: "role", member: m, role: r.value })
                                  }
                                >
                                  Make {r.label.toLowerCase()}
                                </DropdownMenuItem>
                              ))}
                              <DropdownMenuSeparator />
                            </>
                          )}
                          {can.reactivate && (
                            <DropdownMenuItem
                              onClick={() => setConfirm({ kind: "reactivate", member: m })}
                            >
                              Reactivate…
                            </DropdownMenuItem>
                          )}
                          {can.deactivate && (
                            <DropdownMenuItem
                              onClick={() => setConfirm({ kind: "deactivate", member: m })}
                            >
                              Deactivate
                            </DropdownMenuItem>
                          )}
                          {can.remove && (
                            <DropdownMenuItem
                              className="text-destructive"
                              onClick={() => setConfirm({ kind: "remove", member: m })}
                            >
                              Remove from company
                            </DropdownMenuItem>
                          )}
                        </DropdownMenuContent>
                      </DropdownMenu>
                    )}
                  </div>
                </div>
              );
            })}
          </div>
        )}
        {memberPage && memberPage.pages > 1 && (
          <Pager
            page={memberPage.page}
            pages={memberPage.pages}
            total={memberPage.total}
            onPage={(page) => setParams((p) => ({ ...p, page }))}
          />
        )}
      </section>

      {/* Invitations */}
      <section className="space-y-3">
        <div className="flex items-center gap-2">
          <h2 className="text-sm font-semibold flex-1">Invitations</h2>
          <Select
            value={invStatus}
            onValueChange={(v) => {
              setInvStatus(v);
              setInvPage(1);
            }}
          >
            <SelectTrigger className="h-8 w-36 text-xs">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="pending">Pending</SelectItem>
              <SelectItem value="expired">Expired</SelectItem>
              <SelectItem value="revoked">Revoked</SelectItem>
              <SelectItem value="accepted">Accepted</SelectItem>
              <SelectItem value="all">All</SelectItem>
            </SelectContent>
          </Select>
        </div>
        {invLoading ? (
          <Skeleton className="h-20 w-full rounded-lg" />
        ) : invitations.length === 0 ? (
          <p className="text-xs text-muted-foreground">
            No {invStatus === "all" ? "" : invStatus} invitations.
          </p>
        ) : (
          <div className="rounded-lg border border-border divide-y divide-border">
            {invitations.map((inv) => {
              const open = inv.status === "pending" || inv.status === "expired";
              const mayReissue = open && (inv.role !== "admin" || isOwner);
              const delivery = EMAIL_STATUS[inv.email_status];
              return (
                <div key={inv.id} className="flex items-center gap-3 px-4 py-3">
                  <Mail className="h-4 w-4 text-muted-foreground shrink-0" />
                  <div className="flex-1 min-w-0">
                    <div className="text-sm truncate">{inv.email}</div>
                    <div className="text-xs text-muted-foreground">
                      {inv.status === "pending"
                        ? `Expires ${formatDate(inv.expires_at)}`
                        : inv.status === "accepted"
                          ? `Accepted ${formatDate(inv.accepted_at)}`
                          : inv.status === "revoked"
                            ? `Revoked ${formatDate(inv.revoked_at)}`
                            : `Expired ${formatDate(inv.expires_at)}`}
                      {inv.email_send_count > 0 && ` · sent ${inv.email_send_count}×`}
                      {open && delivery?.hint && <span className="block">{delivery.hint}</span>}
                    </div>
                  </div>
                  <div className="flex items-center gap-1.5 shrink-0">
                    <RoleBadge role={inv.role} />
                    <InvitationStatusBadge status={inv.status} />
                    {open && delivery && (
                      <Badge variant="outline" className={`text-[10px] ${delivery.cls}`}>
                        {delivery.label}
                      </Badge>
                    )}
                    {mayReissue && (
                      <>
                        <Button
                          size="icon"
                          variant="ghost"
                          className="h-7 w-7"
                          title={inv.status === "expired" ? "Reissue and send" : "Send again"}
                          disabled={resendInvite.isPending}
                          onClick={() => handleResend(inv)}
                        >
                          <RefreshCw className="h-3.5 w-3.5" />
                        </Button>
                        <Button
                          size="icon"
                          variant="ghost"
                          className="h-7 w-7"
                          title="Copy invitation link"
                          disabled={linkInvite.isPending}
                          onClick={() => handleCopyLink(inv)}
                        >
                          <Link2 className="h-3.5 w-3.5" />
                        </Button>
                      </>
                    )}
                    {inv.status === "pending" && (
                      <Button
                        size="icon"
                        variant="ghost"
                        className="h-7 w-7 text-muted-foreground hover:text-destructive"
                        onClick={() => setConfirm({ kind: "revoke", invitation: inv })}
                        title="Revoke invitation"
                      >
                        <Ban className="h-3.5 w-3.5" />
                      </Button>
                    )}
                  </div>
                </div>
              );
            })}
          </div>
        )}
        {invData && invData.pages > 1 && (
          <Pager
            page={invData.page}
            pages={invData.pages}
            total={invData.total}
            onPage={setInvPage}
          />
        )}
      </section>

      {/* Role guide */}
      <section className="rounded-xl border border-border bg-card p-4 md:p-5 space-y-3">
        <h2 className="text-sm font-semibold">Roles</h2>
        <div className="space-y-2 text-xs text-muted-foreground">
          <div>
            <strong className="text-foreground">Owner</strong> — one admin per company. Grants and
            removes admin rights, sets company limits, transfers ownership (Settings) and requests
            closure.
          </div>
          {ROLES.map((r) => (
            <div key={r.value}>
              <strong className="text-foreground">{r.label}</strong> — {r.description}
            </div>
          ))}
        </div>
        <p className="text-xs text-muted-foreground">
          Portal access does not give machine API access. Your backend uses API keys, not human
          portal accounts.
        </p>
      </section>

      {/* Invite dialog */}
      <Dialog open={inviteOpen} onOpenChange={setInviteOpen}>
        <DialogContent className="sm:max-w-sm">
          <DialogHeader>
            <DialogTitle>Invite a member</DialogTitle>
            <DialogDescription>
              They'll receive an email with a link to join. The invitation holds a seat for 7 days.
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
                  {ROLES.map((r) => (
                    <SelectItem
                      key={r.value}
                      value={r.value}
                      disabled={r.value === "admin" && !isOwner}
                    >
                      {r.label}
                      {r.value === "admin" && !isOwner ? " (owner only)" : ""}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
              <p className="text-xs text-muted-foreground">
                {ROLES.find((r) => r.value === role)?.description}
              </p>
            </div>
            {inviteError && <p className="text-sm text-destructive">{inviteError}</p>}
            <DialogFooter>
              <Button type="button" variant="outline" onClick={() => setInviteOpen(false)}>
                Cancel
              </Button>
              <Button type="submit" disabled={createInvite.isPending || !email.trim()}>
                {createInvite.isPending ? "Sending…" : "Send invite"}
              </Button>
            </DialogFooter>
          </form>
        </DialogContent>
      </Dialog>

      {/* Copied link */}
      <Dialog open={Boolean(copiedLink)} onOpenChange={(v) => !v && setCopiedLink(null)}>
        <DialogContent className="sm:max-w-md">
          <DialogHeader>
            <DialogTitle>Invitation link</DialogTitle>
            <DialogDescription>
              Send this link to {copiedLink?.email} yourself. It is shown only once; a link sent
              earlier by email no longer works.
            </DialogDescription>
          </DialogHeader>
          <Input readOnly value={copiedLink?.url ?? ""} onFocus={(e) => e.currentTarget.select()} />
          <DialogFooter>
            <Button
              onClick={() =>
                copiedLink &&
                navigator.clipboard
                  ?.writeText(copiedLink.url)
                  .then(() => toast.success("Link copied"))
                  .catch(() => toast.error("Copy failed — select the link and copy it manually"))
              }
            >
              Copy
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Confirmations */}
      <AlertDialog open={Boolean(confirm)} onOpenChange={(v) => !v && setConfirm(null)}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>{confirmTitle(confirm)}</AlertDialogTitle>
            <AlertDialogDescription>{confirmText(confirm)}</AlertDialogDescription>
          </AlertDialogHeader>
          {confirm?.kind === "reactivate" && (
            <label className="flex items-start gap-2 text-sm">
              <Checkbox
                checked={requireReset}
                onCheckedChange={(v) => setRequireReset(v === true)}
              />
              <span>
                Require a new password
                <span className="block text-xs text-muted-foreground">
                  The old password stops working and they get a reset link (valid 24 hours) by
                  email.
                </span>
              </span>
            </label>
          )}
          <AlertDialogFooter>
            <AlertDialogCancel>Cancel</AlertDialogCancel>
            <AlertDialogAction
              className={
                confirm?.kind === "remove" ||
                confirm?.kind === "revoke" ||
                confirm?.kind === "deactivate"
                  ? "bg-destructive text-destructive-foreground hover:bg-destructive/90"
                  : undefined
              }
              onClick={runConfirm}
              disabled={memberAction.isPending || revokeInvite.isPending}
            >
              Confirm
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  );
}

function confirmTitle(c: Confirm | null) {
  if (!c) return "";
  if (c.kind === "revoke") return "Revoke invitation?";
  if (c.kind === "role")
    return `Make ${c.member.name} ${ROLE_LABELS[c.role]?.toLowerCase() ?? c.role}?`;
  if (c.kind === "deactivate") return `Deactivate ${c.member.name}?`;
  if (c.kind === "reactivate") return `Reactivate ${c.member.name}?`;
  return `Remove ${c.member.name}?`;
}

function confirmText(c: Confirm | null) {
  if (!c) return "";
  if (c.kind === "revoke") return "The invite link stops working and the seat is freed.";
  if (c.kind === "role")
    return c.role === "viewer"
      ? "Viewers can't own tickets: their open tickets are unassigned."
      : (ROLES.find((r) => r.value === c.role)?.description ?? "");
  if (c.kind === "deactivate")
    return "They are signed out everywhere and their open tickets are unassigned. You can reactivate them later; their seat is freed meanwhile.";
  if (c.kind === "reactivate")
    return "They get access again (needs a free seat) and are told by email.";
  return "Access ends for good and their email is released. Tickets and history are kept. API keys they created keep working.";
}

function Pager({
  page,
  pages,
  total,
  onPage,
}: {
  page: number;
  pages: number;
  total: number;
  onPage: (p: number) => void;
}) {
  return (
    <div className="flex items-center justify-end gap-2 text-xs text-muted-foreground">
      <span>
        Page {page} of {pages} · {total} total
      </span>
      <Button
        size="icon"
        variant="outline"
        className="h-7 w-7"
        disabled={page <= 1}
        onClick={() => onPage(page - 1)}
      >
        <ChevronLeft className="h-3.5 w-3.5" />
      </Button>
      <Button
        size="icon"
        variant="outline"
        className="h-7 w-7"
        disabled={page >= pages}
        onClick={() => onPage(page + 1)}
      >
        <ChevronRight className="h-3.5 w-3.5" />
      </Button>
    </div>
  );
}
