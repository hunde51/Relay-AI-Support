import { createFileRoute } from "@tanstack/react-router";
import { useState } from "react";
import { Shield } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  adminApi,
  getAdminErrorMessage,
  storeAdminSession,
  type AdminSession,
} from "@/lib/api/adminClient";
import {
  MfaEnrollmentPanel,
  RecoveryCodes,
} from "@/dashboards/admin/components/MfaEnrollmentPanel";

export const Route = createFileRoute("/platform-admin/login")({
  head: () => ({ meta: [{ title: "Platform Admin Login — RelayAI" }] }),
  component: AdminLoginPage,
});

type Step =
  | { kind: "password" }
  | { kind: "mfa"; mfaToken: string }
  | { kind: "enroll"; mfaToken: string }
  | { kind: "codes"; codes: string[]; session: AdminSession };

function finishSignIn(session: AdminSession) {
  storeAdminSession(session);
  // Hard navigate so the layout's beforeLoad re-runs with the token in place
  window.location.href = "/platform-admin/";
}

function AdminLoginPage() {
  const [step, setStep] = useState<Step>({ kind: "password" });
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [code, setCode] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  async function handlePassword(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    setLoading(true);
    try {
      const res = await adminApi.login(email, password);
      if ("mfa_required" in res) setStep({ kind: "mfa", mfaToken: res.mfa_token });
      else if ("mfa_enrollment_required" in res) setStep({ kind: "enroll", mfaToken: res.mfa_token });
      else finishSignIn(res);
    } catch (err) {
      setError(getAdminErrorMessage(err, "Invalid email or password."));
    } finally {
      setLoading(false);
    }
  }

  async function handleCode(e: React.FormEvent) {
    e.preventDefault();
    if (step.kind !== "mfa") return;
    setError(null);
    setLoading(true);
    try {
      finishSignIn(await adminApi.mfaVerify(step.mfaToken, code.trim()));
    } catch (err) {
      setError(getAdminErrorMessage(err, "Invalid code."));
      setLoading(false);
    }
  }

  return (
    <div className="min-h-screen flex items-center justify-center bg-background px-4">
      <div className="w-full max-w-sm space-y-6">
        <div className="text-center space-y-2">
          <div className="inline-flex h-12 w-12 items-center justify-center rounded-xl bg-destructive/10 text-destructive mx-auto">
            <Shield className="h-6 w-6" />
          </div>
          <h1 className="text-xl font-semibold">Platform Admin</h1>
          <p className="text-sm text-muted-foreground">RelayAI operator access only</p>
        </div>

        <div className="rounded-xl border border-border bg-card p-6 space-y-4">
          {step.kind === "password" && (
            <form onSubmit={handlePassword} className="space-y-4">
              <div className="space-y-1.5">
                <Label htmlFor="admin-email">Email</Label>
                <Input
                  id="admin-email"
                  type="email"
                  autoComplete="username"
                  placeholder="you@example.com"
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                  required
                  disabled={loading}
                />
              </div>
              <div className="space-y-1.5">
                <Label htmlFor="admin-password">Password</Label>
                <Input
                  id="admin-password"
                  type="password"
                  autoComplete="current-password"
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  required
                  disabled={loading}
                />
              </div>
              {error && (
                <p className="text-sm text-destructive rounded-md bg-destructive/10 px-3 py-2">
                  {error}
                </p>
              )}
              <Button type="submit" className="w-full" disabled={loading}>
                {loading ? "Signing in…" : "Sign in"}
              </Button>
            </form>
          )}

          {step.kind === "mfa" && (
            <form onSubmit={handleCode} className="space-y-4">
              <div className="space-y-1.5">
                <Label htmlFor="admin-code">Authentication code</Label>
                <p className="text-xs text-muted-foreground">
                  Enter the 6-digit code from your authenticator, or one of your recovery codes.
                </p>
                <Input
                  id="admin-code"
                  autoComplete="one-time-code"
                  value={code}
                  onChange={(e) => setCode(e.target.value)}
                  required
                  autoFocus
                  disabled={loading}
                />
              </div>
              {error && (
                <p className="text-sm text-destructive rounded-md bg-destructive/10 px-3 py-2">
                  {error}
                </p>
              )}
              <Button type="submit" className="w-full" disabled={loading}>
                {loading ? "Verifying…" : "Verify"}
              </Button>
            </form>
          )}

          {step.kind === "enroll" && (
            <div className="space-y-3">
              <h2 className="text-sm font-semibold">Set up two-factor authentication</h2>
              <p className="text-xs text-muted-foreground">
                Two-factor authentication is required for platform access.
              </p>
              <MfaEnrollmentPanel
                mfaToken={step.mfaToken}
                onDone={({ recoveryCodes, session }) => {
                  if (session) setStep({ kind: "codes", codes: recoveryCodes, session });
                }}
              />
            </div>
          )}

          {step.kind === "codes" && (
            <div className="space-y-4">
              <RecoveryCodes codes={step.codes} />
              <Button className="w-full" onClick={() => finishSignIn(step.session)}>
                I saved my recovery codes
              </Button>
            </div>
          )}
        </div>

        <p className="text-center text-xs text-muted-foreground">
          Operator access only.{" "}
          <a href="/login" className="underline hover:text-foreground">
            Developer portal →
          </a>
        </p>
      </div>
    </div>
  );
}
