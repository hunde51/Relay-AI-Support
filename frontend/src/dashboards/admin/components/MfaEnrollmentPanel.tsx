/**
 * TOTP enrollment (doc 20): the secret and otpauth URI are shown once for the authenticator app
 * (entered manually or by opening the URI — no QR library is bundled and the secret is never
 * sent to a third-party QR service). After the first code is confirmed the ten recovery codes
 * are shown once.
 */
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  adminApi,
  getAdminErrorMessage,
  type AdminSession,
  type MfaEnrollment,
} from "@/lib/api/adminClient";

export function RecoveryCodes({ codes }: { codes: string[] }) {
  return (
    <div className="space-y-2">
      <p className="text-sm font-medium">Recovery codes — shown once</p>
      <p className="text-xs text-muted-foreground">
        Store them somewhere safe. Each code signs you in once if you lose your authenticator.
      </p>
      <div className="grid grid-cols-2 gap-1.5 rounded-md border border-border bg-muted/40 p-3 font-mono text-xs">
        {codes.map((c) => (
          <span key={c}>{c}</span>
        ))}
      </div>
      <Button
        type="button"
        size="sm"
        variant="outline"
        onClick={() => void navigator.clipboard?.writeText(codes.join("\n"))}
      >
        Copy codes
      </Button>
    </div>
  );
}

export function MfaEnrollmentPanel({
  mfaToken,
  onDone,
}: {
  mfaToken?: string;
  onDone: (result: { recoveryCodes: string[]; session?: AdminSession }) => void;
}) {
  const [enrollment, setEnrollment] = useState<MfaEnrollment | null>(null);
  const [code, setCode] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function start() {
    setBusy(true);
    setError(null);
    try {
      setEnrollment(await adminApi.mfaEnroll(mfaToken));
    } catch (err) {
      setError(getAdminErrorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  async function confirm(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const res = await adminApi.mfaConfirm(code.trim(), mfaToken);
      const session = res.access_token ? (res as AdminSession) : undefined;
      onDone({ recoveryCodes: res.recovery_codes, session });
    } catch (err) {
      setError(getAdminErrorMessage(err, "That code did not match. Try the next one."));
    } finally {
      setBusy(false);
    }
  }

  if (!enrollment) {
    return (
      <div className="space-y-3">
        <p className="text-sm text-muted-foreground">
          Two-factor authentication protects platform access with a code from an authenticator app
          (1Password, Google Authenticator, Authy…).
        </p>
        {error && <p className="text-sm text-destructive">{error}</p>}
        <Button type="button" onClick={start} disabled={busy}>
          {busy ? "Preparing…" : "Set up authenticator"}
        </Button>
      </div>
    );
  }

  return (
    <form onSubmit={confirm} className="space-y-4">
      <div className="space-y-1.5">
        <p className="text-sm">
          Add this account to your authenticator app. Enter the key manually or open the link on a
          device with the app installed.
        </p>
        <div className="rounded-md border border-border bg-muted/40 p-3 space-y-2">
          <div>
            <div className="text-xs text-muted-foreground">Setup key</div>
            <code className="font-mono text-sm break-all">{enrollment.secret}</code>
          </div>
          <a href={enrollment.otpauth_uri} className="text-xs underline break-all">
            Open in authenticator app
          </a>
        </div>
      </div>
      <div className="space-y-1.5">
        <Label htmlFor="mfa-code">First code</Label>
        <Input
          id="mfa-code"
          inputMode="numeric"
          autoComplete="one-time-code"
          maxLength={6}
          value={code}
          onChange={(e) => setCode(e.target.value)}
          required
        />
      </div>
      {error && <p className="text-sm text-destructive">{error}</p>}
      <Button type="submit" disabled={busy || code.trim().length !== 6}>
        {busy ? "Confirming…" : "Confirm"}
      </Button>
    </form>
  );
}
