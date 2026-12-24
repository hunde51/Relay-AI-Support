import { useState, type FormEvent } from "react";
import { createFileRoute, Link } from "@tanstack/react-router";
import { CheckCircle2, Loader2 } from "lucide-react";
import { AuthCardLayout } from "@/features/auth/components/AuthCardLayout";
import { useHydrated } from "@/hooks/use-hydrated";
import { api, getApiErrorMessage } from "@/lib/api/client";

export const Route = createFileRoute("/_public/forgot-password")({
  head: () => ({
    meta: [
      { title: "Forgot Password — RelayAI" },
      { name: "description", content: "Request a password reset link for your RelayAI account." },
    ],
  }),
  component: ForgotPasswordPage,
});

function ForgotPasswordPage() {
  const [email, setEmail] = useState("");
  const [emailError, setEmailError] = useState<string | undefined>();
  const [serverError, setServerError] = useState<string | null>(null);
  const [confirmation, setConfirmation] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const hydrated = useHydrated();

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault();
    setServerError(null);
    setConfirmation(null);

    if (!email.trim() || !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email.trim())) {
      setEmailError("Enter a valid email address.");
      return;
    }
    setEmailError(undefined);

    setSubmitting(true);
    try {
      const res = await api.auth.forgotPassword({ email: email.trim() });
      setConfirmation(res.message);
    } catch (err) {
      setServerError(
        getApiErrorMessage(err, "Unable to process your password reset request right now."),
      );
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <AuthCardLayout
      title="Reset your password"
      subtitle="Enter your work email and we will send a password reset link if an account exists."
      footer={
        <Link to="/login" className="font-medium text-brand hover:underline">
          Back to sign in
        </Link>
      }
    >
      {confirmation ? (
        <div role="status" aria-live="polite" className="space-y-4 text-center">
          <CheckCircle2 className="mx-auto h-9 w-9 text-ok" aria-hidden="true" />
          <p className="text-sm leading-relaxed text-ink">{confirmation}</p>
          <p className="text-xs text-ink-muted">
            Reset links expire after 30 minutes and can only be used once.
          </p>
        </div>
      ) : (
        <form onSubmit={handleSubmit} noValidate className="space-y-4">
          <div className="space-y-1.5">
            <label htmlFor="forgot-email" className="block text-sm font-medium text-ink">
              Work email
            </label>
            <input
              id="forgot-email"
              type="email"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              placeholder="jane@company.com"
              autoComplete="email"
              maxLength={254}
              aria-invalid={Boolean(emailError)}
              aria-describedby={emailError ? "forgot-email-error" : undefined}
              className="w-full rounded-md border border-line-strong bg-raised px-3 py-2 text-sm text-ink placeholder:text-ink-faint focus:border-brand focus:outline-none focus:ring-2 focus:ring-brand/20"
            />
            {emailError && (
              <p id="forgot-email-error" role="alert" className="text-xs text-danger">
                {emailError}
              </p>
            )}
          </div>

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
            <span>{submitting ? "Sending link…" : "Send reset link"}</span>
          </button>
        </form>
      )}
    </AuthCardLayout>
  );
}
