/** Paths a signed-in user is never sent back to. */
const AUTH_PAGES = ["/login", "/signup", "/verify-email", "/forgot-password", "/reset-password"];

/**
 * The post-login destination from ``?redirect=``, only if it is a path on this
 * site. Anything else (absolute URLs, ``//host``, ``/\\host``, auth pages) falls
 * back, so the parameter can never be used as an open redirect.
 */
export function safeRedirect(target: unknown, fallback = "/dashboard"): string {
  if (typeof target !== "string" || target.length > 2048) return fallback;
  if (!target.startsWith("/") || target.startsWith("//") || target.startsWith("/\\"))
    return fallback;
  // eslint-disable-next-line no-control-regex
  if (/[\u0000-\u001f\\]/.test(target)) return fallback;
  const path = target.split(/[?#]/, 1)[0];
  if (AUTH_PAGES.some((p) => path === p || path.startsWith(p + "/"))) return fallback;
  return target;
}
