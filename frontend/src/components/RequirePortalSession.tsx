import { useEffect, type ReactNode } from "react";
import { useNavigate } from "@tanstack/react-router";
import { AlertTriangle, Loader2 } from "lucide-react";
import { ApiError, getApiErrorMessage } from "@/lib/api/client";
import { useAuth } from "@/lib/auth";
import { useCurrentUser } from "@/lib/queries";

/**
 * Gate for every developer-portal page. Nothing of the portal renders until the
 * session is confirmed by the API (``/auth/me``):
 * - no session (never signed in, signed out, other tab signed out) → /login,
 *   remembering the page to come back to;
 * - session rejected (expired and not refreshable, revoked) → cleared, /login;
 * - email not verified → /verify-email;
 * - any other failure (suspended organization, API down) → an error state.
 * The server renders only the loader, so no portal markup is ever sent to a
 * visitor without a session. The API enforces the same rules on every request.
 */
export function RequirePortalSession({ children }: { children: ReactNode }) {
  const { ready, token, userId, logout } = useAuth();
  const navigate = useNavigate();
  const { data: me, error, isLoading, refetch, isFetching } = useCurrentUser(token ? userId : null);

  const signedOut = ready && !token;
  const rejected = error instanceof ApiError && error.status === 401;
  const mustVerify = Boolean(me && me.email_verification_required && !me.email_verified);

  useEffect(() => {
    if (!signedOut && !rejected && !mustVerify) return;
    if (window.location.pathname === "/login") return; // already on its way out
    // The page to return to is read once, at the moment of the decision: this
    // guard may still be mounted for a tick after the URL has moved on.
    const here = window.location.pathname + window.location.search + window.location.hash;
    const toLogin = () => navigate({ to: "/login", search: { redirect: here }, replace: true });
    if (signedOut) {
      toLogin();
    } else if (rejected) {
      logout();
      toLogin();
    } else {
      navigate({ to: "/verify-email", replace: true });
    }
  }, [signedOut, rejected, mustVerify, navigate, logout]);

  if (error && !rejected) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-background px-4">
        <div className="w-full max-w-sm space-y-4 rounded-xl border border-border bg-card p-6 text-center">
          <AlertTriangle className="mx-auto h-8 w-8 text-destructive" aria-hidden="true" />
          <p className="text-sm">{getApiErrorMessage(error, "We could not load your account.")}</p>
          <div className="flex justify-center gap-2">
            <button
              type="button"
              onClick={() => void refetch()}
              disabled={isFetching}
              className="rounded-md bg-primary px-3 py-1.5 text-sm font-medium text-primary-foreground disabled:opacity-60"
            >
              Try again
            </button>
            <button
              type="button"
              onClick={() => {
                logout();
                navigate({ to: "/login" });
              }}
              className="rounded-md border border-border px-3 py-1.5 text-sm font-medium"
            >
              Sign out
            </button>
          </div>
        </div>
      </div>
    );
  }

  if (!ready || !token || isLoading || !me || rejected || mustVerify) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-background">
        <Loader2 className="h-7 w-7 animate-spin text-primary" aria-label="Loading" />
      </div>
    );
  }
  return <>{children}</>;
}
