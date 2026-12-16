import { useCallback, useEffect, useState } from "react";
import { api, ApiError, hasToken, Json, newKey, setRefresher, setToken } from "./api";
import { finishLogin, logoutUrl, refreshAccessToken, startLogin } from "./oidc";

setRefresher(refreshAccessToken);
import { barWidth, deploymentLabel, pct, shortHash } from "./format";

const TABS = ["Evidence", "Lineage", "Impact", "Diff", "Obligations", "Decision", "Rollout", "Audit"] as const;
type Tab = (typeof TABS)[number];

function useLoad<T>(fn: () => Promise<T>, deps: unknown[]) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    let live = true;
    setError(null);   // keep the previous data while reloading: a refresh must not unmount the tab (and its messages)
    fn().then((d) => live && setData(d)).catch((e: ApiError) => live && setError(`${e.status ?? ""} ${e.message}`));
    return () => { live = false; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps);
  return { data, error };
}

function Show<T>({ s, children }: { s: { data: T | null; error: string | null }; children: (d: T) => JSX.Element }) {
  if (s.error) return <p className="err" role="alert">{s.error}</p>;
  if (!s.data) return <p className="muted">Loading…</p>;
  return children(s.data);
}

export function App() {
  const [authed, setAuthed] = useState(hasToken());
  const [caseId, setCaseId] = useState<string | null>(null);
  if (!authed) return <Login onDone={() => setAuthed(true)} />;
  return (
    <>
      <header>
        <h1>Rule approval console</h1>
        <button onClick={() => setCaseId(null)}>Review queue</button>
        <button onClick={() => { setToken(""); window.location.assign(logoutUrl()); }}>Sign out</button>
      </header>
      <main>{caseId ? <CaseView id={caseId} /> : <Queue open={setCaseId} />}</main>
    </>
  );
}

function Login({ onDone }: { onDone: () => void }) {
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(() => new URLSearchParams(window.location.search).has("code"));
  useEffect(() => {
    finishLogin()
      .then(async (t) => { if (t) { setToken(t); await api.cases(); onDone(); } })
      .catch((e) => { setToken(""); setErr((e as Error).message); })
      .finally(() => setBusy(false));
  }, []);
  return (
    <main>
      <div className="card">
        <h2>Sign in</h2>
        <p className="muted">You sign in at the identity provider (Keycloak). Approvers also enter a one-time code.</p>
        <button className="primary" onClick={() => startLogin()} disabled={busy}>{busy ? "Signing in..." : "Sign in with Keycloak"}</button>
        {err && <p className="err" role="alert">{err}</p>}
      </div>
      {new URLSearchParams(window.location.search).has("dev") && <DevTokenLogin onDone={onDone} />}
    </main>
  );
}

/** Development and tests only (open the page with ?dev=1): paste a bearer token instead of the Keycloak login. */
function DevTokenLogin({ onDone }: { onDone: () => void }) {
  const [t, setT] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const go = async () => {
    setToken(t.trim());
    try { await api.cases(); onDone(); } catch (e) { setToken(""); setErr((e as Error).message); }
  };
  return (
    <div className="card">
      <h2>Development sign-in</h2>
      <input aria-label="Bearer token" type="password" value={t} onChange={(e) => setT(e.target.value)} size={60} />{" "}
      <button onClick={go} disabled={!t.trim()}>Use token</button>
      {err && <p className="err" role="alert">{err}</p>}
    </div>
  );
}

function toBase64(buf: ArrayBuffer): string {
  let bin = "";
  const bytes = new Uint8Array(buf);
  for (let i = 0; i < bytes.length; i += 0x8000) bin += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  return btoa(bin);
}

function Submit({ done }: { done: () => void }) {
  const [circular, setCircular] = useState("");
  const [caseId, setCaseId] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [key] = useState(newKey);
  const go = async () => {
    if (!file) return;
    setBusy(true);
    try {
      const r = await api.submit(circular.trim(), caseId.trim(), toBase64(await file.arrayBuffer()), key + circular + caseId);
      setMsg({ ok: true, text: `Submitted: case ${r.case_id} is ${r.status}. The pipeline takes a few minutes with real models.` });
      done();
    } catch (e) { setMsg({ ok: false, text: (e as Error).message }); }
    setBusy(false);
  };
  return (
    <div className="card">
      <h3>Submit a circular (analyst)</h3>
      <p>
        <input aria-label="Circular id" placeholder="circular id, e.g. emandate-2026" value={circular} onChange={(e) => setCircular(e.target.value)} />{" "}
        <input aria-label="Case id" placeholder="case id, e.g. case-1" value={caseId} onChange={(e) => setCaseId(e.target.value)} />{" "}
        <input aria-label="Circular file" type="file" accept=".pdf,.txt,.html" onChange={(e) => setFile(e.target.files?.[0] ?? null)} />{" "}
        <button className="primary" disabled={busy || !file || !circular.trim() || !caseId.trim()} onClick={go}>Submit</button>
      </p>
      {msg && <p role="status" className={msg.ok ? "ok" : "err"}>{msg.text}</p>}
      <p className="muted">Use a new circular id for every run: ids are content addresses and data labels only go up.</p>
    </div>
  );
}

function Queue({ open }: { open: (id: string) => void }) {
  const [rev, setRev] = useState(0);
  const s = useLoad(() => api.cases(), [rev]);
  return (
    <>
    <Submit done={() => setRev((r) => r + 1)} />
    <div className="card">
      <h2>Review queue <button onClick={() => setRev((r) => r + 1)}>Refresh</button></h2>
      <Show s={s}>{(d) => (
        <table>
          <thead><tr><th>Case</th><th>Circular</th><th>Stage</th><th>Risk tier</th><th /></tr></thead>
          <tbody>{d.cases.map((c) => (
            <tr key={c.case_id}>
              <td>{c.case_id}</td><td>{c.circular_id}</td><td>{c.stage}</td><td>{c.risk_tier ?? "-"}</td>
              <td><button onClick={() => open(c.case_id)} aria-label={`Open ${c.case_id}`}>Open</button></td>
            </tr>))}
            {d.cases.length === 0 && <tr><td colSpan={5} className="muted">No cases.</td></tr>}
          </tbody>
        </table>)}
      </Show>
    </div>
    </>
  );
}

function CaseView({ id }: { id: string }) {
  const [tab, setTab] = useState<Tab>("Evidence");
  const [rev, setRev] = useState(0);
  const info = useLoad(() => api.caseInfo(id), [id, rev]);
  // what the system did with the rule after approval; analysts may not read rollouts (403): then show nothing extra
  const dep = useLoad(() => api.rollout(id).then((r) => ({ r })).catch((e: ApiError) => ({ r: null, denied: e.status === 403 })),
    [id, rev, tab]);
  return (
    <>
      <div className="card">
        <h2>Case {id}</h2>
        <Show s={info}>{(c) => (
          <p>
            Stage <b data-testid="stage">{c.stage}</b>
            {dep.data && !(dep.data as Json).denied && deploymentLabel((dep.data as Json).r, c.stage === "Approved") &&
              <> · Deployment <b data-testid="deployment">{deploymentLabel((dep.data as Json).r, c.stage === "Approved")}</b></>}
            {" "}· circular {c.circular_id} · risk tier {c.risk_tier ?? "-"}
            {c.rule && <> · rule <code>{c.rule.rule_id}</code> v{c.rule.version} <code>{shortHash(c.rule.rule_hash)}</code></>}
          </p>)}
        </Show>
      </div>
      <div className="tabs" role="tablist">
        {TABS.map((t) => <button key={t} role="tab" aria-selected={tab === t} onClick={() => setTab(t)}>{t}</button>)}
      </div>
      <Show s={info}>{(c) => (
        <>
          {tab === "Evidence" && <Evidence id={id} />}
          {tab === "Lineage" && <Lineage lineage={c.lineage} />}
          {tab === "Impact" && (c.rule ? <Impact id={id} rule={c.rule} /> : <p className="muted">No rule drafted.</p>)}
          {tab === "Diff" && <DiffView id={id} />}
          {tab === "Obligations" && <Obligations id={id} />}
          {tab === "Decision" && <Decision id={id} info={c} onDone={() => setRev((r) => r + 1)} />}
          {tab === "Rollout" && <Rollout id={id} />}
          {tab === "Audit" && <AuditView id={id} />}
        </>)}
      </Show>
    </>
  );
}

function Evidence({ id }: { id: string }) {
  const s = useLoad(() => api.pack(id), [id]);
  return (
    <Show s={s}>{(p) => (
      <div className="card">
        <h3>Evidence pack <code>{p.id}</code></h3>
        <h4>Risk ranking</h4>
        {p.risk_rank.length ? <ol>{(p.risk_rank as string[]).map((r) => {
          const [sev, ...rest] = r.split(": ");
          return <li key={r}><span className={`pill sev-${sev}`}>{sev}</span> {rest.join(": ")}</li>;
        })}</ol> : <p className="muted">No risks recorded.</p>}
        <h4>Critic findings</h4>
        {p.critic_findings.length ? <ul>{(p.critic_findings as string[]).map((r) => <li key={r}>{r}</li>)}</ul> : <p className="muted">None.</p>}
        <h4>Open questions</h4>
        {p.open_questions.length ? <ul>{(p.open_questions as string[]).map((r) => <li key={r}>{r.startsWith("clar:")
          ? "A question was raised for this case, but its text was not kept (case created before questions were stored in readable form)."
          : r}</li>)}</ul> : <p className="muted">None.</p>}
      </div>)}
    </Show>
  );
}

const LEVELS: [string, string][] = [["clauses", "Clauses"], ["obligations", "Obligations"], ["policy_clause_ids", "Policies"],
  ["mappings", "Mappings"], ["impacts", "Backtests"], ["approvals", "Approvals"], ["deployments", "Deployments"]];

function Lineage({ lineage }: { lineage?: Json }) {
  if (!lineage) return <p className="muted">No lineage yet.</p>;
  return (
    <div className="card">
      <h3>Lineage: clause → obligation → policy → rule → backtest → approval → deployment</h3>
      <ol>
        {LEVELS.slice(0, 4).map(([k, label]) => <li key={k}><b>{label}</b> ({lineage[k].length}): {lineage[k].slice(0, 6).map((x: string) => <code key={x}>{x} </code>)}</li>)}
        <li><b>Rule</b>: <code>{lineage.rule.rule_id}</code> v{lineage.rule.version}</li>
        {LEVELS.slice(4).map(([k, label]) => <li key={k}><b>{label}</b> ({lineage[k].length}): {lineage[k].map((x: string) => <code key={x}>{x} </code>)}</li>)}
      </ol>
    </div>
  );
}

function Impact({ id, rule }: { id: string; rule: Json }) {
  const s = useLoad(() => api.impact(id, rule), [id, rule.rule_hash]);
  return (
    <Show s={s}>{(r) => (
      <div className="card">
        <h3>Backtest impact</h3>
        <p>{r.fires} of {r.records} records fire ({pct(r.fire_rate)})
          {r.delta_vs_current && <> · vs current rule: {r.delta_vs_current.fires_delta >= 0 ? "+" : ""}{r.delta_vs_current.fires_delta} alerts ({pct(r.delta_vs_current.fire_rate_delta)} points)</>}</p>
        <div className="bar" aria-label="fire rate"><div style={{ width: barWidth(r.fires, r.records) + "%" }} /></div>
        {r.guardrail_flags.length > 0 && <p className="err">Guardrail flags: {r.guardrail_flags.join(", ")}</p>}
        <h4>By segment</h4>
        <table><tbody>{(r.by_segment as Json[]).map((s2) => (
          <tr key={s2.segment}><td>{s2.segment}</td><td style={{ width: "50%" }}><div className="bar"><div style={{ width: barWidth(s2.fires, s2.records) + "%" }} /></div></td><td>{s2.fires}/{s2.records} ({pct(s2.fire_rate)})</td></tr>))}</tbody></table>
        <p className="muted">Engine <code>{r.engine_version}</code> · snapshot <code>{shortHash(r.snapshot_hash)}</code> · result <code>{shortHash(r.result_hash)}</code></p>
      </div>)}
    </Show>
  );
}

function DiffView({ id }: { id: string }) {
  const s = useLoad(() => api.pack(id), [id]);
  return (
    <Show s={s}>{(p) => p.diff ? (
      <div className="card">
        <h3>Diff vs previous version</h3>
        <p>v{p.diff.before.version} → v{p.diff.after.version}</p>
        <p>{p.diff.semantic_summary}</p>
        <p>Changed fields: {p.diff.changed_fields.map((f: string) => <code key={f}>{f} </code>)}</p>
        {p.diff.conflicts.length > 0 && <><h4>Potential conflicts</h4><ul>{p.diff.conflicts.map((c: string) => <li key={c}>{c}</li>)}</ul></>}
      </div>) : <p className="muted">New rule: nothing to compare with.</p>}
    </Show>
  );
}

function Obligations({ id }: { id: string }) {
  const s = useLoad(() => api.obligations(id), [id]);
  return (
    <Show s={s}>{(d) => (
      <div className="card">
        <h3>Obligations ({d.obligations.length})</h3>
        {d.obligations.map((o) => (
          <div key={o.id}>
            <b>{o.clause_id}</b> · {o.modality} · <span className={`pill ${o.outcome}`}>{o.outcome_label}</span>
            <p className="muted">{o.reason}</p>
            {o.span ? <blockquote>{o.span}</blockquote> : <p className="muted">Text not shown for your role or label.</p>}
          </div>))}
      </div>)}
    </Show>
  );
}

function Decision({ id, info, onDone }: { id: string; info: Json; onDone: () => void }) {
  const [comment, setComment] = useState("");
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [key] = useState(newKey);   // one key per page view: a double click cannot decide twice
  const act = useCallback(async (d: string) => {
    setBusy(true);
    try {
      const r = await api.decide(id, info.rule, d, comment, key + d);
      setMsg({ ok: true, text: `Recorded: ${r.decision} (${r.approval_id})${r.approval_ref ? ` · token reference ${r.approval_ref}` : ""}` });
      onDone();
    } catch (e) { setMsg({ ok: false, text: (e as Error).message }); }
    setBusy(false);
  }, [id, info, comment, key, onDone]);
  if (!info.rule) return <p className="muted">No rule to decide on.</p>;
  const enabled = info.stage === "PendingApproval";
  return (
    <div className="card">
      <h3>Decision</h3>
      <p>You are approving exactly this content: <code>{info.rule.rule_hash}</code></p>
      <textarea aria-label="Comment" value={comment} onChange={(e) => setComment(e.target.value)} placeholder="Comment (kept in the audit trail)" />
      <p>
        <button className="primary" disabled={!enabled || busy} onClick={() => act("approve")}>Approve</button>{" "}
        <button disabled={!enabled || busy} onClick={() => act("changes")}>Request changes</button>{" "}
        <button className="danger" disabled={!enabled || busy} onClick={() => act("reject")}>Reject</button>
      </p>
      {!enabled && <p className="muted">This case is {info.stage}; it is not awaiting a decision.</p>}
      {msg && <p role="status" className={msg.ok ? "ok" : "err"}>{msg.text}</p>}
      <p className="muted">The server refuses a decision from the requester or the author, and on a different rule hash.</p>
      {info.stage === "Approved" && <Release id={id} info={info} />}
    </div>
  );
}

/** After the first approval: canary and live authority need further distinct approvers (OPA risk tier), then start. */
function Release({ id, info }: { id: string; info: Json }) {
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const [key] = useState(newKey);
  const run = async (label: string, f: () => Promise<Json>) => {
    try {
      const r = await f();
      setMsg({ ok: true, text: `${label}: done${r.required_approvals ? ` (distinct approvers required: ${r.required_approvals})` : ""}` });
    } catch (e) { setMsg({ ok: false, text: `${label}: ${(e as Error).message}` }); }
  };
  return (
    <div>
      <h4>Release</h4>
      <p className="muted">Canary and live need the required number of DISTINCT approvers (never the requester or author). A second approver presses these:</p>
      <p>
        <button onClick={() => run("Canary authority", () => api.stageApproval(id, info.rule, "canary", key + "c"))}>Grant canary authority</button>{" "}
        <button onClick={() => run("Live authority", () => api.stageApproval(id, info.rule, "live", key + "l"))}>Grant live authority</button>{" "}
        <button className="primary" onClick={() => run("Start rollout", () => api.startRollout(id, key + "s"))}>Start rollout</button>
      </p>
      {msg && <p role="status" className={msg.ok ? "ok" : "err"}>{msg.text}</p>}
    </div>
  );
}

function Rollout({ id }: { id: string }) {
  const [rev, setRev] = useState(0);
  const [msg, setMsg] = useState<string | null>(null);
  const s = useLoad(() => api.rollout(id), [id, rev]);
  const act = async (a: string) => {
    try { await api.rolloutAction(id, a, newKey()); setMsg(null); setRev((r) => r + 1); } catch (e) { setMsg((e as Error).message); }
  };
  return (
    <Show s={s}>{(r) => (
      <div className="card">
        <h3>Rollout</h3>
        <p>State <b data-testid="rollout-state">{r.state}</b> · stage {r.stage} · history: {r.history.join(" → ") || "-"}</p>
        {r.breaches.length > 0 && <p className="err">Breaches: {r.breaches.join("; ")}</p>}
        <button className="danger" onClick={() => act("halt")} disabled={!["running"].includes(r.state)}>Halt</button>{" "}
        <button className="danger" onClick={() => act("rollback")} disabled={!["running", "completed"].includes(r.state)}>Roll back</button>{" "}
        <button onClick={() => act("resume")} disabled={!["halted", "rolled_back"].includes(r.state)}>Resume (restarts from shadow)</button>{" "}
        <button onClick={() => act("abandon")} disabled={!["halted", "rolled_back"].includes(r.state)}>Abandon</button>
        {msg && <p className="err" role="alert">{msg}</p>}
        <p className="muted">After a halt a human must decide; nothing resumes by itself.</p>
      </div>)}
    </Show>
  );
}

function AuditView({ id }: { id: string }) {
  const s = useLoad(() => api.audit(id), [id]);
  return (
    <Show s={s}>{(a) => (
      <div className="card">
        <h3>Audit trail <span className={a.verified ? "ok" : "err"}>{a.verified ? "chain verified" : "CHAIN BROKEN"}</span></h3>
        <table><tbody>{(a.events as Json[]).map((e, i) => <tr key={i}><td>{e.ts}</td><td>{e.actor}</td><td>{e.action}</td><td>{e.object_ref}</td></tr>)}</tbody></table>
      </div>)}
    </Show>
  );
}
