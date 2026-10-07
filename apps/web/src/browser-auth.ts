export type AuthenticationLocale = "pt-PT" | "en";
const attemptKey = "topomare-auto-login";
export const AUTH_INVALID_EVENT = "topomare:auth-invalid";
export const SIGNED_OUT_EVENT = "topomare:signed-out";
export function authenticationLocale(): AuthenticationLocale {
  return document.documentElement.lang.startsWith("en") ? "en" : "pt-PT";
}
export function authCopy(locale = authenticationLocale()) {
  return locale === "en" ? {
    checking: "Checking access…", failed: "Could not check your session",
    loop: "Sign-in did not complete. Enable cookies and try again.",
    signedOut: "Signed out of Topo & Maré", login: "Sign in to Topo & Maré",
    hub: "Go to the Hub", logout: "Sign out of Topo & Maré", denied: "Access denied",
  } : {
    checking: "A verificar o acesso…", failed: "Não foi possível verificar a sua sessão",
    loop: "Não foi possível concluir a entrada. Ative os cookies e tente novamente.",
    signedOut: "Sessão terminada em Topo & Maré", login: "Entrar em Topo & Maré",
    hub: "Ir para o Hub", logout: "Sair de Topo & Maré", denied: "Acesso negado",
  };
}
export function loginUrl(prefix: string, locale = authenticationLocale()): string {
  const returnTo = window.location.pathname + window.location.search + window.location.hash;
  return `${prefix}/v1/auth/login?${new URLSearchParams({ returnTo, locale })}`;
}
export function resetLoginAttempt(): void {
  try { window.sessionStorage.removeItem(attemptKey); } catch { /* Storage can be disabled. */ }
}
export function autoSignIn(prefix: string, locale = authenticationLocale()): boolean {
  try {
    const previous = Number(window.sessionStorage.getItem(attemptKey));
    if (previous && Date.now() - previous < 120_000) return false;
    window.sessionStorage.setItem(attemptKey, String(Date.now()));
  } catch { return false; }
  window.location.replace(loginUrl(prefix, locale));
  return true;
}
export async function observedFetch(path: string, init: RequestInit = {}): Promise<Response> {
  const response = await fetch(path, { ...init, credentials: "same-origin", cache: "no-store" });
  if (response.status === 401 && !path.includes("/v1/auth/")) {
    window.dispatchEvent(new Event(AUTH_INVALID_EVENT));
  }
  return response;
}
