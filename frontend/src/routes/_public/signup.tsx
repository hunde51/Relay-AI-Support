import { useState, type FormEvent } from "react";
import { createFileRoute, Link, useNavigate } from "@tanstack/react-router";
import { ArrowRight, Loader2 } from "lucide-react";
import { AuthCardLayout, PasswordField } from "@/features/auth/components/AuthCardLayout";
import { api, getApiErrorMessage } from "@/lib/api/client";
import { useAuth } from "@/lib/auth";

export const Route = createFileRoute("/_public/signup")({
  head: () => ({
    meta: [
      { title: "Create Account — RelayAI" },
      {
        name: "description",
        content: "Create your RelayAI organization and start integrating the API.",
      },
    ],
  }),
  component: SignupPage,
});

type FieldErrors = {
  fullName?: string;
  email?: string;
  companyName?: string;
  password?: string;
};

function SignupPage() {
  const navigate = useNavigate();
  const auth = useAuth();

  const [fullName, setFullName] = useState("");
  const [email, setEmail] = useState("");
  const [companyName, setCompanyName] = useState("");
  const [password, setPassword] = useState("");
  const [errors, setErrors] = useState<FieldErrors>({});
  const [serverError, setServerError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  const validate = (): FieldErrors => {
    const next: FieldErrors = {};
    if (!fullName.trim()) next.fullName = "Enter your full name.";
    if (!email.trim() || !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email.trim())) {
      next.email = "Enter a valid work email address.";
    }
    if (!companyName.trim()) next.companyName = "Enter your company name.";
    if (password.length < 12) {
      next.password = "Password must be at least 12 characters.";
    }
    return next;
  };

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault();
    setServerError(null);
    const nextErrors = validate();
    setErrors(nextErrors);
    if (Object.keys(nextErrors).length > 0) return;

    setSubmitting(true);
    try {
      const res = await api.auth.signup({
        admin_name: fullName.trim(),
        admin_email: email.trim(),
        org_name: companyName.trim(),
        password,
      });
      auth.login({
        token: res.access_token,
        refreshToken: res.refresh_token,
        userId: res.user_id,
        organizationId: res.organization_id,
        role: res.role ?? "admin",
      });
      navigate({ to: "/dashboard" });
    } catch (err) {
      setServerError(getApiErrorMessage(err, "Unable to create your account."));
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <AuthCardLayout
      title="Create your RelayAI account"
      subtitle="Start building intelligent support into your application."
      footer={
        <>
          Already have an account?{" "}
          <Link to="/login" className="font-medium text-[#9C3D32] hover:underline">
            Sign in
          </Link>
        </>
      }
    >
      <form onSubmit={handleSubmit} noValidate className="space-y-4">
        <div className="space-y-1.5">
          <label htmlFor="signup-name" className="block text-sm font-medium text-[#191919]">
            Full name
          </label>
          <input
            id="signup-name"
            type="text"
            value={fullName}
            onChange={(e) => setFullName(e.target.value)}
            placeholder="Jane Smith"
            autoComplete="name"
            aria-invalid={Boolean(errors.fullName)}
            aria-describedby={errors.fullName ? "signup-name-error" : undefined}
            className="w-full rounded-md border border-[#D8D4CC] bg-white px-3 py-2 text-sm text-[#191919] placeholder:text-[#8E8A82] focus:border-[#9C3D32] focus:outline-none focus:ring-2 focus:ring-[#9C3D32]/20"
          />
          {errors.fullName && (
            <p id="signup-name-error" role="alert" className="text-xs text-[#B42318]">
              {errors.fullName}
            </p>
          )}
        </div>

        <div className="space-y-1.5">
          <label htmlFor="signup-email" className="block text-sm font-medium text-[#191919]">
            Work email
          </label>
          <input
            id="signup-email"
            type="email"
            value={email}
            onChange={(e) => setEmail(e.target.value)}
            placeholder="jane@company.com"
            autoComplete="email"
            aria-invalid={Boolean(errors.email)}
            aria-describedby={errors.email ? "signup-email-error" : undefined}
            className="w-full rounded-md border border-[#D8D4CC] bg-white px-3 py-2 text-sm text-[#191919] placeholder:text-[#8E8A82] focus:border-[#9C3D32] focus:outline-none focus:ring-2 focus:ring-[#9C3D32]/20"
          />
          {errors.email && (
            <p id="signup-email-error" role="alert" className="text-xs text-[#B42318]">
              {errors.email}
            </p>
          )}
        </div>

        <div className="space-y-1.5">
          <label htmlFor="signup-company" className="block text-sm font-medium text-[#191919]">
            Company name
          </label>
          <input
            id="signup-company"
            type="text"
            value={companyName}
            onChange={(e) => setCompanyName(e.target.value)}
            placeholder="Acme Inc."
            autoComplete="organization"
            aria-invalid={Boolean(errors.companyName)}
            aria-describedby={errors.companyName ? "signup-company-error" : undefined}
            className="w-full rounded-md border border-[#D8D4CC] bg-white px-3 py-2 text-sm text-[#191919] placeholder:text-[#8E8A82] focus:border-[#9C3D32] focus:outline-none focus:ring-2 focus:ring-[#9C3D32]/20"
          />
          {errors.companyName && (
            <p id="signup-company-error" role="alert" className="text-xs text-[#B42318]">
              {errors.companyName}
            </p>
          )}
        </div>

        <PasswordField
          id="signup-password"
          label="Password"
          value={password}
          onChange={setPassword}
          placeholder="At least 12 characters"
          autoComplete="new-password"
          hint="Use at least 12 characters."
          error={errors.password}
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
          <span>{submitting ? "Creating account…" : "Create account"}</span>
          {!submitting && <ArrowRight className="h-4 w-4" />}
        </button>

        <p className="text-center text-xs leading-relaxed text-[#696969]">
          By creating an account, you agree to our{" "}
          <Link to="/terms" className="text-[#191919] underline hover:text-[#9C3D32]">
            Terms of Service
          </Link>{" "}
          and{" "}
          <Link to="/privacy" className="text-[#191919] underline hover:text-[#9C3D32]">
            Privacy Policy
          </Link>
          .
        </p>
      </form>
    </AuthCardLayout>
  );
}
