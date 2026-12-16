import { createFileRoute } from "@tanstack/react-router";
import { useState } from "react";
import { Shield } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { adminApi, getAdminErrorMessage } from "@/lib/api/adminClient";

export const Route = createFileRoute("/platform-admin/accept")({
  head: () => ({ meta: [{ title: "Join the RelayAI platform admin" }] }),
  component: AcceptInvitationPage,
});

/** Doc 20: a platform admin invitation link (72 h) — set a password, then sign in and enroll MFA. */
function AcceptInvitationPage() {
  const token =
    typeof window !== "undefined"
      ? (new URLSearchParams(window.location.search).get("token") ?? "")
      : "";
  const [name, setName] = useState("");
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState(false);
  const [busy, setBusy] = useState(false);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (password !== confirm) {
      setError("The passwords do not match.");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      await adminApi.acceptInvitation(token, password, name.trim() || undefined);
      setDone(true);
    } catch (err) {
      setError(getAdminErrorMessage(err, "This invitation is invalid or has expired."));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="min-h-screen flex items-center justify-center bg-background px-4">
      <div className="w-full max-w-sm space-y-6">
        <div className="text-center space-y-2">
          <div className="inline-flex h-12 w-12 items-center justify-center rounded-xl bg-destructive/10 text-destructive mx-auto">
            <Shield className="h-6 w-6" />
          </div>
          <h1 className="text-xl font-semibold">Join the platform admin</h1>
        </div>
        <div className="rounded-xl border border-border bg-card p-6">
          {done ? (
            <div className="space-y-4 text-sm">
              <p>Your account is ready. Sign in to set up two-factor authentication.</p>
              <Button
                className="w-full"
                onClick={() => (window.location.href = "/platform-admin/login")}
              >
                Go to sign in
              </Button>
            </div>
          ) : (
            <form onSubmit={submit} className="space-y-4">
              <div className="space-y-1.5">
                <Label htmlFor="accept-name">Name</Label>
                <Input id="accept-name" value={name} onChange={(e) => setName(e.target.value)} />
              </div>
              <div className="space-y-1.5">
                <Label htmlFor="accept-password">Password (12+ characters)</Label>
                <Input
                  id="accept-password"
                  type="password"
                  autoComplete="new-password"
                  minLength={12}
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  required
                />
              </div>
              <div className="space-y-1.5">
                <Label htmlFor="accept-confirm">Repeat password</Label>
                <Input
                  id="accept-confirm"
                  type="password"
                  autoComplete="new-password"
                  value={confirm}
                  onChange={(e) => setConfirm(e.target.value)}
                  required
                />
              </div>
              {error && <p className="text-sm text-destructive">{error}</p>}
              <Button type="submit" className="w-full" disabled={busy || !token}>
                {busy ? "Saving…" : "Create account"}
              </Button>
            </form>
          )}
        </div>
      </div>
    </div>
  );
}
