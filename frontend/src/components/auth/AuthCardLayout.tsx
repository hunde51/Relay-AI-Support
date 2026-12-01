import { useState, type ReactNode } from "react";
import { Link } from "@tanstack/react-router";
import { Eye, EyeOff } from "lucide-react";

export function AuthCardLayout({
  title,
  subtitle,
  children,
  footer,
}: {
  title: string;
  subtitle: string;
  children: ReactNode;
  footer?: ReactNode;
}) {
  return (
    <div className="mx-auto flex min-h-[calc(100vh-14rem)] max-w-md flex-col justify-center px-4 py-12 sm:py-16">
      <div className="mb-8 text-center">
        <Link
          to="/"
          className="inline-flex items-center gap-2 text-xs font-semibold tracking-[0.08em] text-[#191919] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#9C3D32] rounded"
        >
          <span className="flex h-7 w-7 items-center justify-center rounded-md border border-[#E6E3DD] bg-white font-mono text-xs font-semibold text-[#9C3D32]">
            R
          </span>
          RELAYAI
        </Link>
        <h1 className="mt-5 text-2xl font-semibold tracking-tight text-[#191919]">{title}</h1>
        <p className="mt-1.5 text-sm text-[#696969]">{subtitle}</p>
      </div>

      <div className="rounded-xl border border-[#E6E3DD] bg-white p-6 sm:p-7 shadow-xs">
        {children}
      </div>

      {footer && <div className="mt-6 text-center text-sm text-[#696969]">{footer}</div>}
    </div>
  );
}

export function PasswordField({
  id,
  label,
  value,
  onChange,
  placeholder,
  autoComplete,
  error,
  hint,
}: {
  id: string;
  label: string;
  value: string;
  onChange: (value: string) => void;
  placeholder?: string;
  autoComplete?: string;
  error?: string;
  hint?: string;
}) {
  const [visible, setVisible] = useState(false);
  const errorId = error ? `${id}-error` : undefined;
  const hintId = hint ? `${id}-hint` : undefined;

  return (
    <div className="space-y-1.5">
      <label htmlFor={id} className="block text-sm font-medium text-[#191919]">
        {label}
      </label>
      <div className="relative">
        <input
          id={id}
          type={visible ? "text" : "password"}
          value={value}
          onChange={(e) => onChange(e.target.value)}
          placeholder={placeholder}
          autoComplete={autoComplete}
          aria-invalid={Boolean(error)}
          aria-describedby={[errorId, hintId].filter(Boolean).join(" ") || undefined}
          className="w-full rounded-md border border-[#D8D4CC] bg-white px-3 py-2 pr-10 text-sm text-[#191919] placeholder:text-[#8E8A82] transition-colors focus:border-[#9C3D32] focus:outline-none focus:ring-2 focus:ring-[#9C3D32]/20"
        />
        <button
          type="button"
          onClick={() => setVisible((v) => !v)}
          aria-label={visible ? "Hide password" : "Show password"}
          className="absolute right-2.5 top-1/2 -translate-y-1/2 rounded p-1 text-[#696969] hover:text-[#191919] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#9C3D32]"
        >
          {visible ? <EyeOff className="h-4 w-4" /> : <Eye className="h-4 w-4" />}
        </button>
      </div>
      {hint && (
        <p id={hintId} className="text-xs text-[#696969]">
          {hint}
        </p>
      )}
      {error && (
        <p id={errorId} role="alert" className="text-xs text-[#B42318]">
          {error}
        </p>
      )}
    </div>
  );
}
