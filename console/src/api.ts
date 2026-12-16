// Typed client for the internal API. The bearer token lives in sessionStorage only (cleared with the tab).
export type Json = Record<string, any>;

export class ApiError extends Error {
  constructor(public status: number, public code: string, message: string) {
    super(message);
  }
}

const BASE = (import.meta as any).env?.DEV ? "/api" : "";
let token = sessionStorage.getItem("token") ?? "";

export const setToken = (t: string) => {
  token = t;
  t ? sessionStorage.setItem("token", t) : sessionStorage.removeItem("token");
};
export const hasToken = () => token.length > 0;

/** Set by the app: trades the refresh token for a new access token (null = the sign-in is over). */
let refresher: (() => Promise<string | null>) | null = null;
export const setRefresher = (f: () => Promise<string | null>) => { refresher = f; };
let refreshing: Promise<string | null> | null = null;   // one refresh at a time when several calls get 401 together

export function newKey(): string {
  return "ui-" + crypto.randomUUID().replace(/-/g, "").slice(0, 32);
}

async function call<T = Json>(method: string, path: string, body?: unknown, key?: string, retried = false): Promise<T> {
  const headers: Record<string, string> = { Authorization: `Bearer ${token}` };
  if (body !== undefined) headers["Content-Type"] = "application/json";
  if (key) headers["Idempotency-Key"] = key;
  const r = await fetch(BASE + path, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
  if (r.status === 401 && !retried && refresher) {      // access token expired: refresh once and repeat (same idempotency key)
    refreshing ??= refresher().finally(() => { refreshing = null; });
    const fresh = await refreshing;
    if (fresh) { setToken(fresh); return call<T>(method, path, body, key, true); }
    setToken("");                                       // the sign-in is over: back to the sign-in screen, with a reason
    sessionStorage.setItem("signin_notice", "Your session has ended (you signed out, or the sign-in expired). Please sign in again.");
    window.location.reload();
  }
  const text = await r.text();
  const data = text ? JSON.parse(text) : {};
  if (!r.ok) throw new ApiError(r.status, data?.error?.code ?? "error", data?.error?.message ?? r.statusText);
  return data as T;
}

export const api = {
  me: () => call("GET", "/me"),
  cases: () => call<{ cases: Json[] }>("GET", "/cases"),
  caseInfo: (id: string) => call("GET", `/cases/${id}`),
  limits: (id: string) => call("GET", `/cases/${id}/limits`),
  ruleSource: (id: string) => call("GET", `/cases/${id}/rule`),
  pack: (id: string) => call("GET", `/cases/${id}/pack`),
  obligations: (id: string) => call<{ obligations: Json[] }>("GET", `/cases/${id}/obligations`),
  impact: (id: string, rule: Json) =>
    call("GET", `/rules/${rule.rule_id}/versions/${rule.version}/impact?case_id=${encodeURIComponent(id)}`),
  decide: (id: string, rule: Json, decision: string, comment: string, key: string) =>
    call("POST", `/rules/${rule.rule_id}/versions/${rule.version}/decision`,
      { case_id: id, decision, rule_hash: rule.rule_hash, comment }, key),
  submit: (circularId: string, caseId: string, contentB64: string, key: string) =>
    call("POST", "/circulars", { circular_id: circularId, case_id: caseId, content_b64: contentB64 }, key),
  stageApproval: (id: string, rule: Json, stage: "canary" | "live", key: string) =>
    call("POST", `/rules/${rule.rule_id}/versions/${rule.version}/stage-approval`,
      { case_id: id, stage, rule_hash: rule.rule_hash }, key),
  startRollout: (id: string, key: string) => call("POST", `/cases/${id}/rollout`, undefined, key),
  rollout: (id: string) => call("GET", `/cases/${id}/rollout`),
  rolloutAction: (id: string, action: string, key: string) => call("POST", `/cases/${id}/rollout/${action}`, undefined, key),
  audit: (id: string) => call("GET", `/audit?case_id=${encodeURIComponent(id)}`),
};
