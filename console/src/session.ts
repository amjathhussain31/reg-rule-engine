// Keeping a signed-in person signed in: the access token is short, so the console renews it in the background BEFORE it
// ends (and when the tab wakes up). Only when Keycloak itself ends the session does the person see the sign-in page.

/** `exp` (ms since epoch) from a JWT, or null. The signature is NOT checked here: the API does that; this only times
 *  the refresh. */
export function tokenExpiry(token: string): number | null {
  try {
    const part = token.split(".")[1];
    const json = atob(part.replace(/-/g, "+").replace(/_/g, "/").padEnd(Math.ceil(part.length / 4) * 4, "="));
    const exp = JSON.parse(json).exp;
    return typeof exp === "number" ? exp * 1000 : null;
  } catch { return null; }
}

/** Display name from the token (preferred_username); display only, the API decides who you are. */
export function tokenUsername(token: string): string | null {
  try {
    const part = token.split(".")[1];
    const json = atob(part.replace(/-/g, "+").replace(/_/g, "/").padEnd(Math.ceil(part.length / 4) * 4, "="));
    const n = JSON.parse(json).preferred_username;
    return typeof n === "string" ? n : null;
  } catch { return null; }
}

/** How long to wait before renewing: 60 s before expiry, never less than 5 s (no refresh storm), 4 min if unknown. */
export function msUntilRefresh(expMs: number | null, nowMs: number): number {
  if (expMs === null) return 4 * 60_000;
  return Math.max(5_000, expMs - nowMs - 60_000);
}

export const SESSION_ENDED = "Your session has ended (you signed out, or the sign-in expired). Please sign in again.";
export const NOTICE_KEY = "signin_notice";
