// OIDC authorization code + PKCE against Keycloak (public client, no secret, no implicit flow).
// The access token is kept in sessionStorage (this tab only); the verifier and state live there only during the redirect.
const ISSUER: string = (import.meta as any).env?.VITE_OIDC_ISSUER ?? "http://localhost:8080/realms/regengine";
const CLIENT_ID: string = (import.meta as any).env?.VITE_OIDC_CLIENT ?? "regengine-console";

const b64url = (buf: ArrayBuffer | Uint8Array) =>
  btoa(String.fromCharCode(...new Uint8Array(buf as ArrayBuffer))).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
const random = (n = 32) => b64url(crypto.getRandomValues(new Uint8Array(n)));
const redirectUri = () => window.location.origin + "/";

export async function pkcePair(verifier = random(48)) {
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(verifier));
  return { verifier, challenge: b64url(digest) };
}

/** The authorize URL parameters. `prompt=login` always asks for credentials again: a Keycloak session created while an
 *  approver ENROLLS their authenticator has only a password in its `amr`, and silently reusing it makes the API drop the
 *  approver role ("needs one of the roles ..."). A fresh sign-in runs the one-time-code step. */
export function authorizeParams(state: string, challenge: string, redirectUri: string): URLSearchParams {
  return new URLSearchParams({
    response_type: "code", client_id: CLIENT_ID, redirect_uri: redirectUri, scope: "openid", prompt: "login",
    state, code_challenge: challenge, code_challenge_method: "S256",
  });
}

export async function startLogin(): Promise<void> {
  const { verifier, challenge } = await pkcePair();
  const state = random(16);
  sessionStorage.setItem("pkce", JSON.stringify({ verifier, state }));
  const q = authorizeParams(state, challenge, redirectUri());
  window.location.assign(`${ISSUER}/protocol/openid-connect/auth?${q}`);
}

/** If the page was opened by the redirect back from Keycloak, trade the code for a token. Returns it, or null. */
export async function finishLogin(): Promise<string | null> {
  const p = new URLSearchParams(window.location.search);
  const code = p.get("code");
  if (!code) return null;
  const saved = JSON.parse(sessionStorage.getItem("pkce") ?? "{}");
  sessionStorage.removeItem("pkce");
  window.history.replaceState({}, "", window.location.pathname);
  if (!saved.verifier || saved.state !== p.get("state")) throw new Error("sign-in state mismatch: start again");
  const r = await fetch(`${ISSUER}/protocol/openid-connect/token`, {
    method: "POST", headers: { "Content-Type": "application/x-www-form-urlencoded" },
    body: new URLSearchParams({ grant_type: "authorization_code", client_id: CLIENT_ID, code,
      redirect_uri: redirectUri(), code_verifier: saved.verifier }),
  });
  const data = await r.json();
  if (!r.ok || !data.access_token) throw new Error(data.error_description ?? "token request failed");
  if (data.refresh_token) sessionStorage.setItem("refresh", data.refresh_token);
  return data.access_token as string;
}

/** Keycloak access tokens are short (5 minutes). Trade the refresh token (same tab, sessionStorage) for a new access
 *  token; the session keeps its one-time-code evidence (`amr`), so an approver stays an approver. Returns null when the
 *  Keycloak session is over (idle 30 min or signed out): the caller then sends the user to sign in again. */
export async function refreshAccessToken(): Promise<string | null> {
  const refresh = sessionStorage.getItem("refresh");
  if (!refresh) return null;
  try {
    const r = await fetch(`${ISSUER}/protocol/openid-connect/token`, {
      method: "POST", headers: { "Content-Type": "application/x-www-form-urlencoded" },
      body: new URLSearchParams({ grant_type: "refresh_token", client_id: CLIENT_ID, refresh_token: refresh }),
    });
    const data = await r.json();
    if (!r.ok || !data.access_token) { sessionStorage.removeItem("refresh"); return null; }
    if (data.refresh_token) sessionStorage.setItem("refresh", data.refresh_token);
    return data.access_token as string;
  } catch { return null; }
}

export const logoutUrl = () => {
  sessionStorage.removeItem("refresh");
  return `${ISSUER}/protocol/openid-connect/logout?` +
  new URLSearchParams({ client_id: CLIENT_ID, post_logout_redirect_uri: redirectUri() });
};
