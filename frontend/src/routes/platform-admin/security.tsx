import { createFileRoute } from "@tanstack/react-router";
import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { KeyRound } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { adminApi, getAdminErrorMessage, storeAdminSession } from "@/lib/api/adminClient";
import { usePlatformMe } from "@/dashboards/admin/hooks/usePlatformMe";
import {
  MfaEnrollmentPanel,
  RecoveryCodes,
} from "@/dashboards/admin/components/MfaEnrollmentPanel";

export const Route = createFileRoute("/platform-admin/security")({
  head: () => ({ meta: [{ title: "Security — RelayAI Admin" }] }),
  component: SecurityPage,
});

/** Doc 20: the admin's own two-factor setup, recovery codes and password. */
function SecurityPage() {
  const qc = useQueryClient();
  const { data: me } = usePlatformMe();
  const [codes, setCodes] = useState<string[] | null>(null);
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [code, setCode] = useState("");
  const [busy, setBusy] = useState(false);

  async function regenerate() {
    try {
      setCodes((await adminApi.regenerateRecoveryCodes()).recovery_codes);
    } catch (err) {
      toast.error(getAdminErrorMessage(err));
    }
  }

  async function changePassword(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    try {
      storeAdminSession(await adminApi.changePassword(current, next, code.trim() || undefined));
      toast.success("Password changed. Your other sessions were signed out.");
      setCurrent("");
      setNext("");
      setCode("");
    } catch (err) {
      toast.error(getAdminErrorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="px-4 md:px-8 py-6 space-y-6 max-w-2xl mx-auto">
      <header>
        <h1 className="text-xl md:text-2xl font-semibold tracking-tight flex items-center gap-2">
          <KeyRound className="h-5 w-5 text-muted-foreground" />
          Security
        </h1>
        {me && (
          <p className="text-sm text-muted-foreground mt-1">
            {me.email} · role <strong>{me.role}</strong>
          </p>
        )}
      </header>

      <section className="rounded-xl border border-border bg-card p-4 space-y-3">
        <h2 className="text-sm font-semibold">Two-factor authentication</h2>
        {codes ? (
          <RecoveryCodes codes={codes} />
        ) : me?.mfa_enabled ? (
          <div className="space-y-2">
            <p className="text-sm text-muted-foreground">
              Enabled. New recovery codes replace the old ones (you will confirm your identity
              first).
            </p>
            <Button size="sm" variant="outline" onClick={regenerate}>
              Generate new recovery codes
            </Button>
          </div>
        ) : (
          <MfaEnrollmentPanel
            onDone={({ recoveryCodes }) => {
              setCodes(recoveryCodes);
              qc.invalidateQueries({ queryKey: ["platform", "me"] });
            }}
          />
        )}
      </section>

      <section className="rounded-xl border border-border bg-card p-4">
        <form onSubmit={changePassword} className="space-y-3">
          <h2 className="text-sm font-semibold">Change password</h2>
          <div className="space-y-1.5">
            <Label htmlFor="sec-current">Current password</Label>
            <Input
              id="sec-current"
              type="password"
              autoComplete="current-password"
              value={current}
              onChange={(e) => setCurrent(e.target.value)}
              required
            />
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="sec-new">New password (12+ characters)</Label>
            <Input
              id="sec-new"
              type="password"
              autoComplete="new-password"
              minLength={12}
              value={next}
              onChange={(e) => setNext(e.target.value)}
              required
            />
          </div>
          {me?.mfa_enabled && (
            <div className="space-y-1.5">
              <Label htmlFor="sec-code">Authentication code</Label>
              <Input
                id="sec-code"
                autoComplete="one-time-code"
                value={code}
                onChange={(e) => setCode(e.target.value)}
                required
              />
            </div>
          )}
          <Button type="submit" size="sm" disabled={busy}>
            {busy ? "Saving…" : "Change password"}
          </Button>
        </form>
      </section>
    </div>
  );
}
