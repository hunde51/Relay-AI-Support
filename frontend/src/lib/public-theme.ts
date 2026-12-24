import { useCallback, useSyncExternalStore } from "react";

/**
 * Theme of the public website (landing, docs, pricing, auth pages).
 * Dark is the default. The choice lives on <html data-public-theme> and in localStorage,
 * so it survives navigation and refreshes; the tokens in styles.css (.public-theme) read it.
 */

export type PublicTheme = "dark" | "light";

const STORAGE_KEY = "relayai-public-theme";
const EVENT = "relayai-public-theme-change";

/** Inline script for <head>: applies the saved theme before the first paint (no flash). */
export const PUBLIC_THEME_INIT_SCRIPT = `(function(){var t="dark";try{if(localStorage.getItem("${STORAGE_KEY}")==="light")t="light"}catch(e){}document.documentElement.setAttribute("data-public-theme",t)})();`;

function read(): PublicTheme {
  if (typeof document === "undefined") return "dark";
  return document.documentElement.getAttribute("data-public-theme") === "light" ? "light" : "dark";
}

function subscribe(onChange: () => void) {
  const onStorage = (e: StorageEvent) => {
    if (e.key !== STORAGE_KEY) return;
    document.documentElement.setAttribute(
      "data-public-theme",
      e.newValue === "light" ? "light" : "dark",
    );
    onChange();
  };
  window.addEventListener(EVENT, onChange);
  window.addEventListener("storage", onStorage); // keeps other open tabs in step
  return () => {
    window.removeEventListener(EVENT, onChange);
    window.removeEventListener("storage", onStorage);
  };
}

export function setPublicTheme(theme: PublicTheme) {
  document.documentElement.setAttribute("data-public-theme", theme);
  try {
    localStorage.setItem(STORAGE_KEY, theme);
  } catch {
    // Private mode or storage disabled: the theme still applies for this page view.
  }
  window.dispatchEvent(new Event(EVENT));
}

export function usePublicTheme(): [PublicTheme, () => void] {
  const theme = useSyncExternalStore(subscribe, read, () => "dark" as const);
  const toggle = useCallback(() => setPublicTheme(read() === "dark" ? "light" : "dark"), []);
  return [theme, toggle];
}
