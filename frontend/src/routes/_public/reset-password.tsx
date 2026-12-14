import { useEffect, useState, type FormEvent } from "react";
import { createFileRoute, Link } from "@tanstack/react-router";
import { CheckCircle2, Loader2, XCircle } from "lucide-react";
import { AuthCardLayout, PasswordField } from "@/features/auth/components/AuthCardLayout";
import { api, getApiErrorMessage } from "@/lib/api/client";

export const Route = createFileRoute("/_public/reset-password")({
  validateSearch: (search: Record<string, unknown>) => ({
    token: typeof search.token === "string" ? search.token : "",
  }),
  head: () => ({
    meta: [
      { title: "Set New Password — RelayAI" },
      { name: "description", content: "Choose a new password for your RelayAI account." },
    ],
  }),
  component: ResetPasswordPage,
});

function ResetPasswordPage() {
  const { token } = Route.useSearch();

  const [checking, setChecking] = useState(Boolean(token));
  const [tokenValid, setTokenValid] = useState(false);
  const [tokenMessage, setTokenMessage] = useState<string | null>(null);

  const [password, setPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [passwordError, setPasswordError] = useState<string | undefined>();
  const [confirmError, setConfirmError] = useState<string | undefined>();
  const [serverError, setServerError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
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

    const pErr = password.length < 12 ? "Password must be at least 12 characters." : undefined;
    const cErr = confirmPassword !== password ? "Passwords do not match." : undefined;
    setPasswordError(pErr);
    setConfirmError(cErr);
    if (pErr || cErr) return;

    setSubmitting(true);
    try {
      const res = await api.auth.resetPassword({ token, new_password: password });
      setSuccessMsg(res.message);
    } catch (err) {
      setServerError(getApiErrorMessage(err, "Failed to update password."));
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <AuthCardLayout
      title="Choose a new password"
      subtitle="Set a strong password for your RelayAI account."
      footer={
        <Link to="/login" className="font-medium text-[#9C3D32] hover:underline">
          Back to sign in
        </Link>
      }
    >
      {checking ? (
        <div className="flex flex-col items-center gap-3 py-6 text-center">
          <Loader2 className="h-6 w-6 animate-spin text-[#9C3D32]" />
          <p className="text-sm text-[#696969]">Verifying your reset link…</p>
        </div>
      ) : successMsg ? (
        <div role="status" aria-live="polite" className="space-y-4 text-center">
          <CheckCircle2 className="mx-auto h-9 w-9 text-[#23865B]" aria-hidden="true" />
          <p className="text-sm text-[#191919]">{successMsg}</p>
          <Link
            to="/login"
            className="inline-flex w-full items-center justify-center rounded-md bg-[#9C3D32] px-4 py-2.5 text-sm font-medium text-white hover:bg-[#843228]"
          >
            Sign in with new password
          </Link>
        </div>
      ) : !tokenValid ? (
        <div role="alert" className="space-y-4 text-center">
          <XCircle className="mx-auto h-9 w-9 text-[#B42318]" aria-hidden="true" />
          <p className="text-sm text-[#191919]">
            {tokenMessage ?? "This reset link is invalid or has expired."}
          </p>
          <Link
            to="/forgot-password"
            className="inline-flex w-full items-center justify-center rounded-md border border-[#E6E3DD] bg-[#F7F6F2] px-4 py-2.5 text-sm font-medium text-[#191919] hover:bg-[#EFECE5]"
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
            placeholder="At least 12 characters"
            autoComplete="new-password"
            hint="Use at least 12 characters."
            error={passwordError}
          />

          <PasswordField
            id="reset-confirm"
            label="Confirm new password"
            value={confirmPassword}
            onChange={setConfirmPassword}
            placeholder="Re-enter your password"
            autoComplete="new-password"
            error={confirmError}
          />

          {serverError && (
            <div
              role="alert"
              className="rounded-md border border-[#B42318]/25 bg-[#B42318]/5 px-3 py-2.5 text-xs text-[#B42318]"
            >
              {serverError}
            </div>
          )}

          <button
            type="submit"
            disabled={submitting}
            className="inline-flex w-full items-center justify-center gap-2 rounded-md bg-[#9C3D32] px-4 py-2.5 text-sm font-medium text-white transition-colors hover:bg-[#843228] disabled:opacity-60 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#9C3D32] focus-visible:ring-offset-2"
          >
            {submitting && <Loader2 className="h-4 w-4 animate-spin" />}
            <span>{submitting ? "Updating password…" : "Update password"}</span>
          </button>
        </form>
      )}
    </AuthCardLayout>
  );
}
