import { useState, type FormEvent } from "react";
import { createFileRoute, Link, useNavigate } from "@tanstack/react-router";
import { ArrowRight, Loader2 } from "lucide-react";
import {
  AuthCardLayout,
  PasswordField,
  TextField,
} from "@/features/auth/components/AuthCardLayout";
import {
  EMAIL_MAX_LENGTH,
  NAME_MAX_LENGTH,
  ORG_NAME_MAX_LENGTH,
  PASSWORD_HINT,
  PASSWORD_MAX_LENGTH,
  PASSWORD_MIN_LENGTH,
  PASSWORD_PLACEHOLDER,
  PASSWORD_TOO_SHORT,
} from "@/features/auth/constants";
import { useHydrated } from "@/hooks/use-hydrated";
import { api, getApiErrorMessage, getApiFieldErrors, isSignupPending } from "@/lib/api/client";
import { clearPendingSignup, savePendingSignup } from "@/features/auth/pending-signup";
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

/** API request field → form field. */
const SERVER_FIELDS: Record<string, keyof FieldErrors> = {
  admin_name: "fullName",
  admin_email: "email",
  org_name: "companyName",
  password: "password",
};

function SignupPage() {
  const navigate = useNavigate();
  const auth = useAuth();
  const hydrated = useHydrated();

  const [fullName, setFullName] = useState("");
  const [email, setEmail] = useState("");
  const [companyName, setCompanyName] = useState("");
  const [password, setPassword] = useState("");
  const [errors, setErrors] = useState<FieldErrors>({});
  const [serverError, setServerError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  const validate = (): FieldErrors => {
    const next: FieldErrors = {};
    const name = fullName.trim();
    if (!name) next.fullName = "Enter your full name.";
    else if (name.length > NAME_MAX_LENGTH) {
      next.fullName = `Name must be at most ${NAME_MAX_LENGTH} characters.`;
    }
    const mail = email.trim();
    if (!mail || mail.length > EMAIL_MAX_LENGTH || !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(mail)) {
      next.email = "Enter a valid work email address.";
    }
    const company = companyName.trim();
    if (!company) next.companyName = "Enter your company name.";
    else if (company.length > ORG_NAME_MAX_LENGTH) {
      next.companyName = `Company name must be at most ${ORG_NAME_MAX_LENGTH} characters.`;
    }
    if (password.length < PASSWORD_MIN_LENGTH) next.password = PASSWORD_TOO_SHORT;
    return next;
  };

  /** Editing a field clears its error, so stale messages never linger. */
  const edit = (field: keyof FieldErrors, set: (v: string) => void) => (value: string) => {
    set(value);
    if (errors[field]) setErrors((prev) => ({ ...prev, [field]: undefined }));
  };

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault();
    if (submitting) return;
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
      if (isSignupPending(res)) {
        // No account yet: it is created once the emailed code is entered.
        savePendingSignup({ signupToken: res.signup_token, email: res.email });
        navigate({ to: "/verify-email" });
        return;
      }
      clearPendingSignup();
      auth.login({
        token: res.access_token,
        refreshToken: res.refresh_token,
        userId: res.user_id,
        organizationId: res.organization_id,
        role: res.role ?? "admin",
      });
      navigate({ to: "/dashboard" });
    } catch (err) {
      const fieldErrors: FieldErrors = {};
      for (const [key, message] of Object.entries(getApiFieldErrors(err))) {
        const field = SERVER_FIELDS[key];
        if (field) fieldErrors[field] = message;
      }
      if (Object.keys(fieldErrors).length > 0) {
        setErrors(fieldErrors);
      } else {
        setServerError(getApiErrorMessage(err, "Unable to create your account."));
      }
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
          <Link to="/login" className="font-medium text-brand hover:underline">
            Sign in
          </Link>
        </>
      }
    >
      <form onSubmit={handleSubmit} noValidate className="space-y-4">
        <TextField
          id="signup-name"
          label="Full name"
          value={fullName}
          onChange={edit("fullName", setFullName)}
          placeholder="Jane Smith"
          autoComplete="name"
          maxLength={NAME_MAX_LENGTH}
          error={errors.fullName}
        />

        <TextField
          id="signup-email"
          label="Work email"
          type="email"
          value={email}
          onChange={edit("email", setEmail)}
          placeholder="jane@company.com"
          autoComplete="email"
          maxLength={EMAIL_MAX_LENGTH}
          error={errors.email}
        />

        <TextField
          id="signup-company"
          label="Company name"
          value={companyName}
          onChange={edit("companyName", setCompanyName)}
          placeholder="Acme Inc."
          autoComplete="organization"
          maxLength={ORG_NAME_MAX_LENGTH}
          error={errors.companyName}
        />

        <PasswordField
          id="signup-password"
          label="Password"
          value={password}
          onChange={edit("password", setPassword)}
          placeholder={PASSWORD_PLACEHOLDER}
          autoComplete="new-password"
          hint={PASSWORD_HINT}
          maxLength={PASSWORD_MAX_LENGTH}
          error={errors.password}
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
          <span>{submitting ? "Creating account…" : "Create account"}</span>
          {!submitting && <ArrowRight className="h-4 w-4" />}
        </button>

        <p className="text-center text-xs leading-relaxed text-ink-muted">
          By creating an account, you agree to our{" "}
          <Link to="/terms" className="text-ink underline hover:text-brand">
            Terms of Service
          </Link>{" "}
          and{" "}
          <Link to="/privacy" className="text-ink underline hover:text-brand">
            Privacy Policy
          </Link>
          .
        </p>
      </form>
    </AuthCardLayout>
  );
}
