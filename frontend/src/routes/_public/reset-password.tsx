import { useEffect, useState, type FormEvent } from "react";
import { createFileRoute, Link } from "@tanstack/react-router";
import { CheckCircle2, Loader2, XCircle } from "lucide-react";
import { AuthCardLayout, PasswordField } from "@/features/auth/components/AuthCardLayout";
import { useHydrated } from "@/hooks/use-hydrated";
import { api, getApiErrorCode, getApiErrorMessage, getApiFieldErrors } from "@/lib/api/client";
import {
  PASSWORD_HINT,
  PASSWORD_MAX_LENGTH,
  PASSWORD_MIN_LENGTH,
  PASSWORD_PLACEHOLDER,
  PASSWORD_TOO_SHORT,
} from "@/features/auth/constants";

export const Route = createFileRoute("/_public/reset-password")({
  validateSearch: (search: Record<string, unknown>) => ({
    token: typeof search.token === "string" ? search.token : "",
  }),
  head: () => ({
    meta: [
      { title: "Set New Password — RelayAI" },
      { name: "description", content: "Choose a new password for your RelayAI account." },
      // The URL carries a single-use reset token: never send it to other sites.
      { name: "referrer", content: "no-referrer" },
    ],
  }),
  component: ResetPasswordPage,
});

function ResetPasswordPage() {
  const search = Route.useSearch();
  // Read once: the token is then removed from the address bar and history.
  const [token] = useState(search.token);
  useEffect(() => {
    if (token && window.location.search.includes("token=")) {
      window.history.replaceState(window.history.state, "", window.location.pathname);
    }
  }, [token]);

  const [checking, setChecking] = useState(Boolean(token));
  const [tokenValid, setTokenValid] = useState(false);
  const [tokenMessage, setTokenMessage] = useState<string | null>(null);

  const [password, setPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [passwordError, setPasswordError] = useState<string | undefined>();
  const [confirmError, setConfirmError] = useState<string | undefined>();
  const [serverError, setServerError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const hydrated = useHydrated();
  const [successMsg, setSuccessMsg] = useState<string | null>(null);

  useEffect(() => {
    if (!token) {
      setChecking(false);
      setTokenValid(false);
      setTokenMessage("Missing password reset token. Request a new reset link.");
      return;
    }

    let cancelled = false;
    setChecking(true);
    api.auth
      .validateResetToken(token)
      .then((res) => {
        if (cancelled) return;
        setTokenValid(res.valid);
        if (!res.valid) setTokenMessage(res.message);
      })
      .catch((err) => {
        if (cancelled) return;
        setTokenValid(false);
        setTokenMessage(getApiErrorMessage(err, "Unable to verify reset link."));
      })
      .finally(() => {
        if (!cancelled) setChecking(false);
      });

    return () => {
      cancelled = true;
    };
  }, [token]);

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault();
    setServerError(null);

    const pErr = password.length < PASSWORD_MIN_LENGTH ? PASSWORD_TOO_SHORT : undefined;
    const cErr = confirmPassword !== password ? "Passwords do not match." : undefined;
    setPasswordError(pErr);
    setConfirmError(cErr);
    if (pErr || cErr) return;

    setSubmitting(true);
    try {
      const res = await api.auth.resetPassword({ token, new_password: password });
      setSuccessMsg(res.message);
    } catch (err) {
      const fieldError = getApiFieldErrors(err).new_password;
      if (fieldError) setPasswordError(fieldError);
      else if (getApiErrorCode(err) === "invalid_reset_token") {
        // Expired or replaced while the form was open.
        setTokenValid(false);
        setTokenMessage(getApiErrorMessage(err, "This reset link is invalid or has expired."));
      } else setServerError(getApiErrorMessage(err, "Failed to update password."));
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <AuthCardLayout
      title="Choose a new password"
      subtitle="Set a strong password for your RelayAI account."
      footer={
        <Link to="/login" className="font-medium text-brand hover:underline">
          Back to sign in
        </Link>
      }
    >
      {checking ? (
        <div className="flex flex-col items-center gap-3 py-6 text-center">
          <Loader2 className="h-6 w-6 animate-spin text-brand" />
          <p className="text-sm text-ink-muted">Verifying your reset link…</p>
        </div>
      ) : successMsg ? (
        <div role="status" aria-live="polite" className="space-y-4 text-center">
          <CheckCircle2 className="mx-auto h-9 w-9 text-ok" aria-hidden="true" />
          <p className="text-sm text-ink">{successMsg}</p>
          <Link
            to="/login"
            className="inline-flex w-full items-center justify-center rounded-md bg-brand px-4 py-2.5 text-sm font-medium text-on-brand hover:bg-brand-hover"
          >
            Sign in with new password
          </Link>
        </div>
      ) : !tokenValid ? (
        <div role="alert" className="space-y-4 text-center">
          <XCircle className="mx-auto h-9 w-9 text-danger" aria-hidden="true" />
          <p className="text-sm text-ink">
            {tokenMessage ?? "This reset link is invalid or has expired."}
          </p>
          <Link
            to="/forgot-password"
            className="inline-flex w-full items-center justify-center rounded-md border border-line bg-page px-4 py-2.5 text-sm font-medium text-ink hover:bg-page-alt"
          >
            Request a new reset link
          </Link>
        </div>
      ) : (
        <form onSubmit={handleSubmit} noValidate className="space-y-4">
          <PasswordField
            id="reset-password"
            label="New password"
            value={password}
            onChange={setPassword}
            placeholder={PASSWORD_PLACEHOLDER}
            autoComplete="new-password"
            hint={PASSWORD_HINT}
            maxLength={PASSWORD_MAX_LENGTH}
            error={passwordError}
          />

          <PasswordField
            id="reset-confirm"
            label="Confirm new password"
            value={confirmPassword}
            onChange={setConfirmPassword}
            placeholder="Re-enter your password"
            autoComplete="new-password"
            maxLength={PASSWORD_MAX_LENGTH}
            error={confirmError}
          />

          {serverError && (
            <div
              role="alert"
              className="rounded-md border border-danger/25 bg-danger/5 px-3 py-2.5 text-xs text-danger"
            >
              {serverError}
            </div>
          )}

          <button
            type="submit"
            disabled={submitting || !hydrated}
            className="inline-flex w-full items-center justify-center gap-2 rounded-md bg-brand px-4 py-2.5 text-sm font-medium text-on-brand transition-colors hover:bg-brand-hover disabled:opacity-60 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand focus-visible:ring-offset-2"
          >
            {submitting && <Loader2 className="h-4 w-4 animate-spin" />}
            <span>{submitting ? "Updating password…" : "Update password"}</span>
          </button>
        </form>
      )}
    </AuthCardLayout>
  );
}
