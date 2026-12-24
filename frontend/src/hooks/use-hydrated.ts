import { useEffect, useState } from "react";

/**
 * False during SSR and the first client render, true once React has hydrated.
 * Forms disable submit until then: a click before hydration would otherwise
 * run the browser's native submit instead of the React handler.
 */
export function useHydrated(): boolean {
  const [hydrated, setHydrated] = useState(false);
  useEffect(() => setHydrated(true), []);
  return hydrated;
}
