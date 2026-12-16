import { Link } from "@tanstack/react-router";
import { AlertTriangle } from "lucide-react";
import { useCurrentOrganization } from "@/lib/queries";

/**
 * Doc 20: shown across the portal while RelayAI has suspended the organization or scheduled its
 * closure. Only the owner can sign in then, with a restricted view (status and data export).
 */
export function OrganizationStatusBanner() {
  const { data: org } = useCurrentOrganization();
  if (!org || (org.status !== "suspended" && org.status !== "closing")) return null;

  const closing = org.status === "closing";
  return (
    <div className="border-b border-destructive/30 bg-destructive/10 px-4 md:px-8 py-3 text-sm">
      <div className="flex items-start gap-2 max-w-5xl mx-auto">
        <AlertTriangle className="h-4 w-4 mt-0.5 text-destructive shrink-0" />
        <div className="space-y-1">
          <p className="font-medium">
            {closing
              ? "This organization is scheduled for closure"
              : "This organization is suspended"}
          </p>
          {org.customer_message && <p>{org.customer_message}</p>}
          {closing && org.closure_scheduled_for && (
            <p>
              Data will be deleted on {new Date(org.closure_scheduled_for).toLocaleDateString()}.
            </p>
          )}
          {org.restricted && (
            <p className="text-xs text-muted-foreground">
              Access is limited to the organization status and data export.{" "}
              <Link to="/settings" className="underline">
                Export your data
              </Link>
            </p>
          )}
        </div>
      </div>
    </div>
  );
}
