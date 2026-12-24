/**
 * A signup waiting for its email code lives only in this tab (sessionStorage):
 * the server holds a pending record, no account exists until the code is entered.
 */
const KEY = "relayai-pending-signup";

export type PendingSignup = { signupToken: string; email: string };

export function savePendingSignup(value: PendingSignup): void {
  sessionStorage.setItem(KEY, JSON.stringify(value));
}

export function readPendingSignup(): PendingSignup | null {
  if (typeof window === "undefined") return null;
  try {
    const parsed = JSON.parse(sessionStorage.getItem(KEY) ?? "null") as PendingSignup | null;
    return parsed?.signupToken && parsed.email ? parsed : null;
  } catch {
    return null;
  }
}

export function clearPendingSignup(): void {
  sessionStorage.removeItem(KEY);
}
