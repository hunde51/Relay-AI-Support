import { useEffect, type ReactNode } from "react";
import { useNavigate } from "@tanstack/react-router";
import { Loader2 } from "lucide-react";
import { useHydrated } from "@/hooks/use-hydrated";
import { useAuth } from "@/lib/auth";
import { useCurrentUser } from "@/lib/queries";

/**
 * Keeps a signed-in user whose email is not verified out of the portal: they
 * are sent to /verify-email to enter the emailed code. The API enforces the
 * same rule (403 email_not_verified), this only avoids showing a broken page.
 */
export function RequireVerifiedEmail({ children }: { children: ReactNode }) {
  const hydrated = useHydrated();
  const { userId } = useAuth();
  const { data: me, isLoading } = useCurrentUser(userId);
  const navigate = useNavigate();
  const mustVerify = Boolean(me && me.email_verification_required && !me.email_verified);

  useEffect(() => {
    if (mustVerify) navigate({ to: "/verify-email", replace: true });
  }, [mustVerify, navigate]);

  if (!hydrated || (userId && isLoading) || mustVerify) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-background">
        <Loader2 className="h-7 w-7 animate-spin text-primary" aria-label="Loading" />
      </div>
    );
  }
  return <>{children}</>;
}
