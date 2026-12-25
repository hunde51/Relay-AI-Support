import { useEffect, useState, type FormEvent } from "react";
import { createFileRoute, Link, useNavigate } from "@tanstack/react-router";
import { Loader2 } from "lucide-react";
import { AuthCardLayout, PasswordField } from "@/features/auth/components/AuthCardLayout";
import { useHydrated } from "@/hooks/use-hydrated";
import { api, getApiErrorMessage } from "@/lib/api/client";
import { useAuth } from "@/lib/auth";
import { PASSWORD_MAX_LENGTH } from "@/features/auth/constants";
import { safeRedirect } from "@/lib/auth/redirect";

export const Route = createFileRoute("/_public/login")({
  // Where to go after signing in (set by the portal guard). Checked by safeRedirect.
  validateSearch: (search: Record<string, unknown>): { redirect?: string } =>
    typeof search.redirect === "string" ? { redirect: search.redirect } : {},
  head: () => ({
    meta: [
      { title: "Sign in — RelayAI" },
      { name: "description", content: "Sign in to manage your RelayAI company account." },
    ],
  }),
  component: LoginPage,
});

function LoginPage() {
  const navigate = useNavigate();
  const auth = useAuth();
  const { redirect } = Route.useSearch();
  const target = safeRedirect(redirect);

  // Already signed in: the sign-in form has nothing to do.
  useEffect(() => {
    if (auth.ready && auth.token) navigate({ href: target, replace: true });
  }, [auth.ready, auth.token, target, navigate]);

  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [emailError, setEmailError] = useState<string | undefined>();
  const [passwordError, setPasswordError] = useState<string | undefined>();
  const [serverError, setServerError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const hydrated = useHydrated();

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault();
    setServerError(null);

    const eErr = !email.trim() ? "Enter your email address." : undefined;
    const pErr = !password ? "Enter your password." : undefined;
    setEmailError(eErr);
    setPasswordError(pErr);
    if (eErr || pErr) return;

    setSubmitting(true);
    try {
      const res = await api.auth.login({ email: email.trim(), password });
      auth.login({
        token: res.access_token,
        refreshToken: res.refresh_token,
        userId: res.user_id,
        organizationId: res.organization_id,
        role: res.role,
      });
      navigate({ href: target, replace: true });
    } catch (err) {
      setServerError(getApiErrorMessage(err, "Invalid email or password."));
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <AuthCardLayout
      title="Welcome back."
      subtitle="Sign in to manage your RelayAI company account."
      footer={
        <>
          Don&apos;t have an account?{" "}
          <Link to="/signup" className="font-medium text-brand hover:underline">
            Create an account
          </Link>
        </>
      }
    >
      <form onSubmit={handleSubmit} noValidate className="space-y-4">
        <div className="space-y-1.5">
          <label htmlFor="login-email" className="block text-sm font-medium text-ink">
            Work email
          </label>
          <input
            id="login-email"
            type="email"
            value={email}
            onChange={(e) => setEmail(e.target.value)}
            placeholder="jane@company.com"
            autoComplete="email"
            maxLength={254}
            aria-invalid={Boolean(emailError)}
            aria-describedby={emailError ? "login-email-error" : undefined}
            className="w-full rounded-md border border-line-strong bg-raised px-3 py-2 text-sm text-ink placeholder:text-ink-faint focus:border-brand focus:outline-none focus:ring-2 focus:ring-brand/20"
          />
          {emailError && (
            <p id="login-email-error" role="alert" className="text-xs text-danger">
              {emailError}
            </p>
          )}
        </div>

        <div className="space-y-1">
          <PasswordField
            id="login-password"
            label="Password"
            value={password}
            onChange={setPassword}
            placeholder="Enter your password"
            autoComplete="current-password"
            maxLength={PASSWORD_MAX_LENGTH}
            error={passwordError}
          />
          <div className="flex justify-end">
            <Link
              to="/forgot-password"
              className="text-xs font-medium text-ink-muted hover:text-brand hover:underline"
            >
              Forgot password?
            </Link>
          </div>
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
          <span>{submitting ? "Signing in…" : "Sign in"}</span>
        </button>
      </form>
    </AuthCardLayout>
  );
}
