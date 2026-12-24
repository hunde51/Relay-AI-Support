import { useEffect, useRef, useState, type FormEvent } from "react";
import { createFileRoute, Link, useNavigate } from "@tanstack/react-router";
import { useQueryClient } from "@tanstack/react-query";
import { ArrowRight, Loader2, MailCheck } from "lucide-react";
import { AuthCardLayout } from "@/features/auth/components/AuthCardLayout";
import { useHydrated } from "@/hooks/use-hydrated";
import { api, getApiErrorMessage, getApiFieldErrors } from "@/lib/api/client";
import { useAuth } from "@/lib/auth";
import { useCurrentUser } from "@/lib/queries";

export const Route = createFileRoute("/_public/verify-email")({
  head: () => ({
    meta: [
      { title: "Verify Email — RelayAI" },
      { name: "description", content: "Enter the code we emailed you to confirm your address." },
    ],
  }),
  component: VerifyEmailPage,
});

const CODE_LENGTH = 6;
const RESEND_COOLDOWN_SECONDS = 60;

function VerifyEmailPage() {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const hydrated = useHydrated();
  const { token: sessionToken, userId, logout } = useAuth();
  const { data: me, isLoading } = useCurrentUser(userId);

  const [code, setCode] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [resending, setResending] = useState(false);
  // The signup email was just sent, so the first resend waits a minute too.
  const [cooldown, setCooldown] = useState(RESEND_COOLDOWN_SECONDS);
  const inputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    if (cooldown <= 0) return;
    const t = window.setTimeout(() => setCooldown((c) => c - 1), 1000);
    return () => window.clearTimeout(t);
  }, [cooldown]);

  // Nothing to do here once verified (or when this server does not require it).
  useEffect(() => {
    if (me && (me.email_verified || !me.email_verification_required)) {
      navigate({ to: "/dashboard", replace: true });
    }
  }, [me, navigate]);

  useEffect(() => {
    if (hydrated && me) inputRef.current?.focus();
  }, [hydrated, me]);

  const submit = async (value: string) => {
    if (submitting) return;
    if (value.length !== CODE_LENGTH) {
      setError(`Enter the ${CODE_LENGTH}-digit code from the email.`);
      return;
    }
    setSubmitting(true);
    setError(null);
    setNotice(null);
    try {
      await api.auth.verifyEmail(value);
      await queryClient.invalidateQueries({ queryKey: ["auth", "me"] });
      navigate({ to: "/dashboard", replace: true });
    } catch (err) {
      setError(
        getApiFieldErrors(err).code ?? getApiErrorMessage(err, "Could not verify the code."),
      );
      setCode("");
      inputRef.current?.focus();
    } finally {
      setSubmitting(false);
    }
  };

  const onChange = (raw: string) => {
    const digits = raw.replace(/\D/g, "").slice(0, CODE_LENGTH);
    setCode(digits);
    if (error) setError(null);
    // Pasting or typing the last digit submits straight away.
    if (digits.length === CODE_LENGTH) void submit(digits);
  };

  const onSubmit = (e: FormEvent) => {
    e.preventDefault();
    void submit(code);
  };

  const resend = async () => {
    setResending(true);
    setError(null);
    setNotice(null);
    try {
      const res = await api.auth.resendVerification();
      setNotice(res.message);
      setCooldown(RESEND_COOLDOWN_SECONDS);
    } catch (err) {
      setError(getApiErrorMessage(err, "Could not send a new code."));
    } finally {
      setResending(false);
    }
  };

  const signOut = () => {
    logout();
    navigate({ to: "/login" });
  };

  if (hydrated && !sessionToken) {
    return (
      <AuthCardLayout
        title="Verify your email"
        subtitle="Sign in to enter your verification code."
        footer={null}
      >
        <Link
          to="/login"
          className="inline-flex w-full items-center justify-center gap-2 rounded-md bg-brand px-4 py-2.5 text-sm font-medium text-on-brand hover:bg-brand-hover"
        >
          Sign in <ArrowRight className="h-4 w-4" />
        </Link>
      </AuthCardLayout>
    );
  }

  if (!hydrated || isLoading || !me || me.email_verified || !me.email_verification_required) {
    return (
      <AuthCardLayout title="Verify your email" subtitle="One moment…" footer={null}>
        <div className="flex justify-center py-6">
          <Loader2 className="h-7 w-7 animate-spin text-brand" aria-label="Loading" />
        </div>
      </AuthCardLayout>
    );
  }

  return (
    <AuthCardLayout
      title="Check your email"
      subtitle="Enter the 6-digit code to finish creating your account."
      footer={
        <>
          Wrong account?{" "}
          <button
            type="button"
            onClick={signOut}
            className="font-medium text-brand hover:underline"
          >
            Sign out
          </button>
        </>
      }
    >
      <form onSubmit={onSubmit} noValidate className="space-y-5">
        <div className="flex items-start gap-3 rounded-md border border-line bg-raised-2 px-3 py-3 text-sm">
          <MailCheck className="mt-0.5 h-4 w-4 shrink-0 text-brand" aria-hidden="true" />
          <p className="text-ink-muted">
            We sent a code to <span className="font-medium text-ink">{me.email}</span>. It expires
            in 15 minutes.
          </p>
        </div>

        <div className="space-y-1.5">
          <label htmlFor="verify-code" className="block text-sm font-medium text-ink">
            Verification code
          </label>
          <input
            ref={inputRef}
            id="verify-code"
            value={code}
            onChange={(e) => onChange(e.target.value)}
            inputMode="numeric"
            autoComplete="one-time-code"
            pattern="[0-9]*"
            maxLength={CODE_LENGTH}
            placeholder="000000"
            disabled={submitting}
            aria-invalid={Boolean(error)}
            aria-describedby={error ? "verify-code-error" : undefined}
            className={`w-full rounded-md border bg-raised px-3 py-3 text-center font-mono text-2xl tracking-[0.5em] text-ink placeholder:text-ink-faint focus:border-brand focus:outline-none focus:ring-2 focus:ring-brand/20 ${error ? "border-danger/60" : "border-line-strong"}`}
          />
          {error && (
            <p id="verify-code-error" role="alert" className="text-xs text-danger">
              {error}
            </p>
          )}
          {notice && (
            <p role="status" className="text-xs text-ok">
              {notice}
            </p>
          )}
        </div>

        <button
          type="submit"
          disabled={submitting || code.length !== CODE_LENGTH}
          className="inline-flex w-full items-center justify-center gap-2 rounded-md bg-brand px-4 py-2.5 text-sm font-medium text-on-brand transition-colors hover:bg-brand-hover disabled:opacity-60"
        >
          {submitting && <Loader2 className="h-4 w-4 animate-spin" />}
          {submitting ? "Verifying…" : "Verify email"}
        </button>

        <p className="text-center text-xs text-ink-muted">
          Didn&apos;t get it? Check your spam folder or{" "}
          {cooldown > 0 ? (
            <span>send a new code in {cooldown}s</span>
          ) : (
            <button
              type="button"
              onClick={resend}
              disabled={resending}
              className="font-medium text-brand hover:underline disabled:opacity-60"
            >
              {resending ? "sending…" : "send a new code"}
            </button>
          )}
          .
        </p>
      </form>
    </AuthCardLayout>
  );
}
