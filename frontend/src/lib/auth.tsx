// Re-export everything from the canonical location so existing
// imports like @/lib/auth still resolve during the transition period.
export { AuthProvider, useAuth } from "./auth/auth";
