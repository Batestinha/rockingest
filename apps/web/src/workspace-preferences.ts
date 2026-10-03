// Workspace preference contract v1. Keep the copies in child applications identical.
// These values affect presentation only; they never carry identity or authorization.
export type WorkspaceTheme = "light" | "dark";
export type WorkspaceLanguage = "pt" | "en";
export interface WorkspacePreferences { version: 1; theme: WorkspaceTheme; language: WorkspaceLanguage }
export const preferenceKey = "topomare-ui-preferences-v1";

export function parsePreferences(value: string | null | undefined): WorkspacePreferences | undefined {
  try {
    const p: unknown = JSON.parse(value ?? "null");
    if (p && typeof p === "object" && "version" in p && p.version === 1 &&
        "theme" in p && (p.theme === "light" || p.theme === "dark") &&
        "language" in p && (p.language === "pt" || p.language === "en")) {
      return { version: 1, theme: p.theme, language: p.language };
    }
  } catch { /* Invalid or older cookies must not break an application. */ }
  return undefined;
}

export function preferencesFromCookie(cookie: string): WorkspacePreferences | undefined {
  for (const part of cookie.split(";")) {
    const [name, ...value] = part.trim().split("=");
    if (name !== preferenceKey) continue;
    try {
      const preferences = parsePreferences(decodeURIComponent(value.join("=")));
      if (preferences) return preferences;
    } catch { /* Ignore malformed percent encoding. */ }
  }
  return undefined;
}

const defaults: WorkspacePreferences = { version: 1, theme: "dark", language: "pt" };
let current: WorkspacePreferences = defaults;
let cookieDomain = "";

// The deployment contract places each child directly below the Hub hostname.
// Localhost and IP-based development keep preferences on the current host.
export function preferenceDomain(hostname: string, scope: "hub" | "child"): string {
  if (!hostname.includes(".") || /^[\d.]+$/u.test(hostname) || hostname.includes(":")) return "";
  return scope === "child" && hostname.split(".").length > 2 ? hostname.slice(hostname.indexOf(".") + 1) : hostname;
}
const listeners = new Set<() => void>();

function apply(next: WorkspacePreferences): void {
  const changed = next.theme !== current.theme || next.language !== current.language;
  current = changed ? next : current;
  if (typeof document !== "undefined") {
    document.documentElement.dataset.theme = current.theme;
    document.documentElement.style.colorScheme = current.theme;
    document.documentElement.lang = current.language === "pt" ? "pt-PT" : "en";
    try { window.localStorage.setItem(preferenceKey, JSON.stringify(current)); } catch { /* Optional offline cache. */ }
  }
  if (changed) for (const listener of listeners) listener();
}

function cookiePreferences(): WorkspacePreferences | undefined {
  try { return preferencesFromCookie(document.cookie); } catch { return undefined; }
}

export function initializePreferences(initial: Partial<Omit<WorkspacePreferences, "version">> = {}, scope: "hub" | "child" = "child"): WorkspacePreferences {
  cookieDomain = preferenceDomain(window.location.hostname, scope);
  let cached: WorkspacePreferences | undefined;
  try { cached = parsePreferences(window.localStorage.getItem(preferenceKey)); } catch { /* Storage can be blocked. */ }
  apply(cookiePreferences() ?? cached ?? { ...defaults, ...initial });
  return current;
}

export function getPreferences(): WorkspacePreferences { return current; }

function refresh(): void {
  const shared = cookiePreferences();
  if (shared) apply(shared);
}

// Every app publishes to the same Hub domain. Read the latest shared choice
// first so changing one field cannot overwrite a newer choice in another tab.
export function publishPreferences(change: Partial<Omit<WorkspacePreferences, "version">>): void {
  const next = { ...(cookiePreferences() ?? current), ...change };
  if (!parsePreferences(JSON.stringify(next))) return;
  apply(next);
  try {
    const domain = cookieDomain ? `; Domain=${cookieDomain}` : "";
    const secure = window.location.protocol === "https:" ? "; Secure" : "";
    document.cookie = `${preferenceKey}=${encodeURIComponent(JSON.stringify(current))}; Path=/; Max-Age=31536000; SameSite=Lax${domain}${secure}`;
  } catch { /* The current page still works if cookies are disabled. */ }
}

let stopWatching: (() => void) | undefined;
export function subscribePreferences(listener: () => void): () => void {
  listeners.add(listener);
  if (!stopWatching) {
    const visible = () => { if (document.visibilityState !== "hidden") refresh(); };
    // Cookies do not emit cross-origin storage events. One watcher per app
    // preserves forms while refreshing visible tabs and pages returning to focus.
    const timer = window.setInterval(visible, 1500);
    window.addEventListener("focus", refresh);
    window.addEventListener("pageshow", refresh);
    document.addEventListener("visibilitychange", visible);
    stopWatching = () => {
      window.clearInterval(timer);
      window.removeEventListener("focus", refresh);
      window.removeEventListener("pageshow", refresh);
      document.removeEventListener("visibilitychange", visible);
      stopWatching = undefined;
    };
  }
  refresh();
  return () => {
    listeners.delete(listener);
    if (!listeners.size) stopWatching?.();
  };
}
