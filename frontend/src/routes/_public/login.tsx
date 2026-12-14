import { useState, type FormEvent } from "react";
import { createFileRoute, Link, useNavigate } from "@tanstack/react-router";
import { Loader2 } from "lucide-react";
import { AuthCardLayout, PasswordField } from "@/features/auth/components/AuthCardLayout";
import { api, getApiErrorMessage } from "@/lib/api/client";
import { useAuth } from "@/lib/auth";

export const Route = createFileRoute("/_public/login")({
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

  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [emailError, setEmailError] = useState<string | undefined>();
  const [passwordError, setPasswordError] = useState<string | undefined>();
  const [serverError, setServerError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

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
      navigate({ to: "/dashboard" });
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
          <Link to="/signup" className="font-medium text-[#9C3D32] hover:underline">
            Create an account
          </Link>
        </>
      }
    >
      <form onSubmit={handleSubmit} noValidate className="space-y-4">
        <div className="space-y-1.5">
          <label htmlFor="login-email" className="block text-sm font-medium text-[#191919]">
            Work email
          </label>
          <input
            id="login-email"
            type="email"
            value={email}
            onChange={(e) => setEmail(e.target.value)}
            placeholder="jane@company.com"
            autoComplete="email"
            aria-invalid={Boolean(emailError)}
            aria-describedby={emailError ? "login-email-error" : undefined}
            className="w-full rounded-md border border-[#D8D4CC] bg-white px-3 py-2 text-sm text-[#191919] placeholder:text-[#8E8A82] focus:border-[#9C3D32] focus:outline-none focus:ring-2 focus:ring-[#9C3D32]/20"
          />
          {emailError && (
            <p id="login-email-error" role="alert" className="text-xs text-[#B42318]">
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
            error={passwordError}
          />
          <div className="flex justify-end">
            <Link
              to="/forgot-password"
              className="text-xs font-medium text-[#696969] hover:text-[#9C3D32] hover:underline"
            >
              Forgot password?
            </Link>
          </div>
        </div>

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
          <span>{submitting ? "Signing in…" : "Sign in"}</span>
        </button>
      </form>
    </AuthCardLayout>
  );
}
