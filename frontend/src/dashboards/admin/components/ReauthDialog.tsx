/**
 * Step-up re-authentication (doc 20). Registers itself as the admin client's re-auth handler:
 * when a sensitive action answers 401 ``reauth_required`` this dialog asks for the password
 * (and the authenticator or recovery code when MFA is on), stores the 10-minute token and lets
 * the client retry the request once.
 */
import { type ReactNode, useCallback, useEffect, useRef, useState } from "react";
import { ShieldCheck } from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  adminApi,
  getAdminErrorMessage,
  setReauthHandler,
  storeReauthToken,
} from "@/lib/api/adminClient";

export function ReauthProvider({ children }: { children: ReactNode }) {
  const [open, setOpen] = useState(false);
  const [password, setPassword] = useState("");
  const [code, setCode] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const resolver = useRef<((ok: boolean) => void) | null>(null);

  const ask = useCallback(
    () =>
      new Promise<boolean>((resolve) => {
        resolver.current?.(false);
        resolver.current = resolve;
        setPassword("");
        setCode("");
        setError(null);
        setOpen(true);
      }),
    [],
  );

  useEffect(() => {
    setReauthHandler(ask);
    return () => setReauthHandler(null);
  }, [ask]);

  function finish(ok: boolean) {
    resolver.current?.(ok);
    resolver.current = null;
    setOpen(false);
  }

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const res = await adminApi.reauth(password, code.trim() || undefined);
      storeReauthToken(res.reauth_token, res.expires_in);
      finish(true);
    } catch (err) {
      setError(getAdminErrorMessage(err, "Re-authentication failed."));
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      {children}
      <Dialog open={open} onOpenChange={(v) => !v && finish(false)}>
        <DialogContent className="sm:max-w-sm">
          <form onSubmit={submit} className="space-y-4">
            <DialogHeader>
              <DialogTitle className="flex items-center gap-2">
                <ShieldCheck className="h-4 w-4" />
                Confirm it&apos;s you
              </DialogTitle>
              <DialogDescription>
                This action is sensitive. Enter your password and, if two-factor authentication is
                on, a code from your authenticator (or a recovery code). Valid for 10 minutes.
              </DialogDescription>
            </DialogHeader>
            <div className="space-y-1.5">
              <Label htmlFor="reauth-password">Password</Label>
              <Input
                id="reauth-password"
                type="password"
                autoComplete="current-password"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                required
                autoFocus
              />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="reauth-code">Authentication code</Label>
              <Input
                id="reauth-code"
                inputMode="numeric"
                autoComplete="one-time-code"
                placeholder="123456"
                value={code}
                onChange={(e) => setCode(e.target.value)}
              />
            </div>
            {error && <p className="text-sm text-destructive">{error}</p>}
            <DialogFooter>
              <Button type="button" variant="outline" onClick={() => finish(false)}>
                Cancel
              </Button>
              <Button type="submit" disabled={busy || !password}>
                {busy ? "Checking…" : "Confirm"}
              </Button>
            </DialogFooter>
          </form>
        </DialogContent>
      </Dialog>
    </>
  );
}
