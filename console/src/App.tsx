import { useCallback, useEffect, useState } from "react";
import { api, ApiError, hasToken, Json, newKey, setRefresher, setToken } from "./api";
import { finishLogin, logoutUrl, refreshAccessToken, startLogin } from "./oidc";

setRefresher(refreshAccessToken);
import { barWidth, deploymentLabel, pct, shortHash } from "./format";
import { splitConditions, plain } from "./conditions";
import { diffRows, jsonLines } from "./linediff";
import { columnLabel, fieldLabel, flipSentence } from "./limits";
import { SETTLED, STEPS, STEP_TAB, stepStates } from "./pipeline";
import { msUntilRefresh, NOTICE_KEY, SESSION_ENDED, tokenExpiry, tokenUsername } from "./session";

const TABS = ["Evidence", "Lineage", "Impact", "Difference", "Obligations", "Decision", "Rollout", "Audit"] as const;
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
  // Keep the sign-in alive: renew the access token before it ends and when the tab wakes up; only an ended Keycloak
  // session (signed out elsewhere, or idle past the realm's limit) sends the person back to the sign-in page.
  useEffect(() => {
    if (!authed) return;
    let timer: number | undefined;
    const end = () => { setToken(""); sessionStorage.setItem(NOTICE_KEY, SESSION_ENDED); setAuthed(false); };
    const renew = async () => {
      const t = await refreshAccessToken();
      if (t) { setToken(t); schedule(); } else end();
    };
    const schedule = () => {
      window.clearTimeout(timer);
      timer = window.setTimeout(renew, msUntilRefresh(tokenExpiry(sessionStorage.getItem("token") ?? ""), Date.now()));
    };
    const wake = () => {
      if (document.visibilityState !== "visible") return;
      const exp = tokenExpiry(sessionStorage.getItem("token") ?? "");
      if (exp === null || exp - Date.now() < 90_000) renew(); else schedule();
    };
    schedule();
    document.addEventListener("visibilitychange", wake);
    return () => { window.clearTimeout(timer); document.removeEventListener("visibilitychange", wake); };
  }, [authed]);
  if (!authed) return <Login onDone={() => setAuthed(true)} />;
  return (
    <>
      <header>
        <div className="brand">
          <h1>Live Rule Engine</h1>
          <span className="tagline">AI drafts · Code validates · A human decides</span>
        </div>
        <span className="spacer" />
        <button onClick={() => setCaseId(null)}>Review queue</button>
        <Profile />
        <button onClick={() => { setToken(""); window.location.assign(logoutUrl()); }}>Sign out</button>
      </header>
      <main>{caseId ? <CaseView id={caseId} /> : <Queue open={setCaseId} />}</main>
    </>
  );
}

/** Who you are and which roles count in this session (from the API, not from the token the browser holds). */
function Profile() {
  const s = useLoad(() => api.me(), []);
  const name = (s.data as Json | null)?.username ?? tokenUsername(sessionStorage.getItem("token") ?? "") ?? "signed in";
  const d = s.data as Json | null;
  return (
    <div className="profile" data-testid="profile" title={d ? `subject ${d.subject}` : undefined}>
      <span className="who">{name}</span>
      {d && d.roles.length === 0 && <span className="pill role none">no role</span>}
      {d && (d.roles as string[]).map((r) => <span key={r} className={`pill role ${r}`}>{r}</span>)}
      {d && (d.inactive_roles as string[]).map((r) => (
        <span key={r} className="pill role inactive"
          title="You hold this role, but this session has no one-time code. Sign out and sign in again with your authenticator code.">
          {r} (inactive: no one-time code)
        </span>))}
      {s.error && <span className="muted">roles unavailable</span>}
    </div>
  );
}

function Login({ onDone }: { onDone: () => void }) {
  const [err, setErr] = useState<string | null>(null);
  const [notice] = useState(() => { const n = sessionStorage.getItem(NOTICE_KEY); sessionStorage.removeItem(NOTICE_KEY); return n; });
  const [busy, setBusy] = useState(() => new URLSearchParams(window.location.search).has("code"));
  useEffect(() => {
    finishLogin()
      .then(async (t) => { if (t) { setToken(t); await api.cases(); onDone(); } })
      .catch((e) => { setToken(""); setErr((e as Error).message); })
      .finally(() => setBusy(false));
  }, []);
  return (
    <div className="login-page">
      <div className="login-card">
        <div className="login-brand">
          <div className="login-logo" aria-hidden="true">L</div>
          <h1>Live Rule Engine</h1>
          <p className="muted">Regulatory circular to live rule: review, approve, roll out, roll back.</p>
        </div>
        {notice && <p className="login-notice" role="status">{notice}</p>}
        {err && <p className="login-error" role="alert">{err}</p>}
        <button className="primary wide" onClick={() => startLogin()} disabled={busy}>
          {busy ? "Signing in..." : "Sign in"}
        </button>
        <p className="login-help">
          You sign in on the bank's identity service. <b>Approvers</b> also enter a one-time code from their
          authenticator app. Your role (<b>analyst</b>, <b>approver</b> or <b>auditor</b>) is shown in the top bar once you are in.
        </p>
      </div>
      {new URLSearchParams(window.location.search).has("dev") && <DevTokenLogin onDone={onDone} />}
    </div>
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
  // while the workflow is still running, look again every 3 s so the strip moves by itself
  const stage = (info.data as Json | null)?.stage as string | undefined;
  useEffect(() => {
    if (!stage || SETTLED.has(stage)) return;
    const t = window.setInterval(() => setRev((r) => r + 1), 3000);
    return () => window.clearInterval(t);
  }, [stage]);
  // what the system did with the rule after approval; analysts may not read rollouts (403): then show nothing extra
  const dep = useLoad(() => api.rollout(id).then((r) => ({ r })).catch((e: ApiError) => ({ r: null, denied: e.status === 403 })),
    [id, rev, tab]);
  return (
    <>
      <Show s={info}>{(c) => <Stepper stage={c.stage} onStep={(t) => setTab(t as Tab)} current={tab} />}</Show>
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
          {tab === "Difference" && <DiffView id={id} />}
          {tab === "Obligations" && <Obligations id={id} />}
          {tab === "Decision" && <Decision id={id} info={c} onDone={() => setRev((r) => r + 1)} />}
          {tab === "Rollout" && <Rollout id={id} />}
          {tab === "Audit" && <AuditView id={id} />}
        </>)}
      </Show>
    </>
  );
}

function Stepper({ stage, onStep, current }: { stage: string; onStep: (tab: string) => void; current: string }) {
  const states = stepStates(stage);
  const mark = (x: string) => (x === "done" ? "✓" : x === "waiting" || x === "running" ? "⏱" : x === "stopped" ? "–" : "");
  const meta = (x: string) => (x === "waiting" ? "Paused" : x === "running" ? "Running…" : x === "pending" ? "Pending" : x === "stopped" ? "Skipped" : "Done");
  return (
    <ol className="stepper" aria-label="Pipeline">
      {STEPS.map((st, i) => {
        const tab = STEP_TAB[i];
        return (
          <li key={st.name} className={`step ${st.actor.toLowerCase()} ${states[i]} ${tab === current ? "current" : ""}`}
            aria-current={states[i] === "waiting" || states[i] === "running" ? "step" : undefined}>
            <button className="step-btn" disabled={!tab} onClick={() => tab && onStep(tab)}
              aria-label={`${i + 1}. ${st.name}: ${meta(states[i])}${tab ? `, open ${tab}` : ""}`}>
              <span className="step-name">{i + 1}. {st.name} <span className={`step-mark ${states[i]}`}>{mark(states[i])}</span></span>
              <span className="step-meta">{meta(states[i])}</span>
            </button>
          </li>);
      })}
    </ol>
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
    <>
    <Show s={s}>{(r) => (
      <div className="card">
        <h3>Backtest impact</h3>
        <div className="kpis">
          <div className="kpi"><span>Records replayed</span><b>{r.records}</b><small>replayed records</small></div>
          <div className="kpi"><span>Alerts fired</span><b>{r.fires}</b><small>{pct(r.fire_rate)} of records</small></div>
          {r.delta_vs_current && <div className="kpi"><span>Change vs current rule</span><b>{r.delta_vs_current.fires_delta >= 0 ? "+" : ""}{r.delta_vs_current.fires_delta}</b><small>alerts</small></div>}
          <div className="kpi good"><span>Guardrail flags</span><b>{r.guardrail_flags.length}</b><small>{r.guardrail_flags.length ? "review before approving" : "none raised"}</small></div>
        </div>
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
    <LimitsGrid id={id} rule={rule} />
    </>
  );
}

function DiffView({ id }: { id: string }) {
  const s = useLoad(() => api.pack(id), [id]);
  const src = useLoad(() => api.ruleSource(id), [id]);
  const [open, setOpen] = useState<string | null>(null);
  const r = src.data as Json | null;
  return (
    <>
    {r && (
      <div className="card">
        <h3>Rule conditions <span className="muted">(click one to see the clause it came from)</span></h3>
        {splitConditions(r.rule.when).map((c) => (
          <button key={c} className="cond-row" onClick={() => setOpen(c)}><code>{c}</code><span>View clause</span></button>))}
        {open !== null && <ClauseModal src={r} condition={open} onClose={() => setOpen(null)} />}
      </div>)}
    <Show s={s}>{(p) => p.diff ? (
      <div className="card">
        <h3>Difference vs previous version</h3>
        <p>v{p.diff.before.version} → v{p.diff.after.version}</p>
        <p>{p.diff.semantic_summary}</p>
        <p>Changed fields: {p.diff.changed_fields.map((f: string) => <code key={f}>{f} </code>)}</p>
        {p.diff.conflicts.length > 0 && <><h4>Potential conflicts</h4><ul>{p.diff.conflicts.map((c: string) => <li key={c}>{c}</li>)}</ul></>}
      </div>) : <p className="muted">New rule: nothing to compare with.</p>}
    </Show>
    {r && r.previous && <FullDiff src={r} />}
    </>
  );
}

/** The full rule JSON, old version on the left and new on the right; red = removed, green = added, amber = changed. */
function FullDiff({ src }: { src: Json }) {
  const prev = src.previous as Json | null;
  const rows = diffRows(prev ? jsonLines(prev) : [], jsonLines(src.full));
  const mark = (k: string, side: "l" | "r") => (k === "same" ? " " : k === "chg" ? "~" : side === "l" ? "-" : "+");
  return (
    <div className="card">
      <h3>Rule diff: previous version vs drafted rule</h3>
      {!prev && <p className="muted">This is a new rule: there is no earlier version, so every line counts as added.</p>}
      <div className="diff2">
        <div className="diff-head"><b>{prev ? `Old rule ${prev.id} v${prev.version}` : "No earlier version"}</b></div>
        <div className="diff-head"><b>New rule {src.full.id} v{src.full.version}</b></div>
        {rows.map((r, i) => (
          <div key={i} className="diff-row">
            <pre className={`dl ${r.left === null ? "empty" : r.kind === "del" ? "del" : r.kind === "chg" ? "chg" : ""}`}>{r.left === null ? " " : `${mark(r.kind, "l")} ${r.left}`}</pre>
            <pre className={`dl ${r.right === null ? "empty" : r.kind === "add" ? "add" : r.kind === "chg" ? "chg" : ""}`}>{r.right === null ? " " : `${mark(r.kind, "r")} ${r.right}`}</pre>
          </div>))}
      </div>
    </div>
  );
}

/** What the rule does just below, on and just above each limit, for made-up records run through the real evaluator. */
function LimitsGrid({ id, rule }: { id: string; rule: Json }) {
  const s = useLoad(() => api.limits(id), [id, rule.rule_hash]);
  return (
    <Show s={s}>{(g: Json) => {
      if (!g.supported) return <div className="card"><h3>Rule at its limits</h3><p className="muted">{g.reason}</p></div>;
      const rows = g.rows as (string | null)[];
      const cells = g.cells as boolean[][];
      const cols = g.columns as Json[];
      const held = Object.entries(g.held as Record<string, string>);
      return (
        <div className="card">
          <h3>Rule at its limits <span className="muted">(what the rule does; compare with the clause)</span></h3>
          <table className="limits">
            <thead><tr><th>{fieldLabel(g.row_field)}</th>{cols.map((c) => <th key={String(c.value)}>{columnLabel(g.column_field)}: {c.label}</th>)}</tr></thead>
            <tbody>{rows.map((r, ri) => (
              <tr key={String(r)}>
                <td><b>{r ?? "no numeric limit"}</b></td>
                {cols.map((c, ci) => {
                  const flip = ri > 0 && cells[ri][ci] !== cells[ri - 1][ci];
                  return <td key={String(c.value)} className={`lim ${cells[ri][ci] ? "alert" : "quiet"} ${flip ? "flip" : ""}`}>
                    {cells[ri][ci] ? "Alert" : "No alert"}{flip ? " ◂ changes here" : ""}</td>;
                })}
              </tr>))}
            </tbody>
          </table>
          <ul>{cols.map((c, ci) => { const t = flipSentence(rows, cells, ci, `${columnLabel(g.column_field)} ${c.label}`); return t ? <li key={ci}>{t}</li> : null; })}</ul>
          {held.length > 0 && <p className="muted">Other conditions held at: {held.map(([k, v]) => `${k.replace("txn.", "")} = ${v}`).join(", ")}.</p>}
          <p className="muted">{g.note}.</p>
        </div>);
    }}</Show>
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
      <h3>Human approval gate {info.stage === "PendingApproval" && <span className="chip human">Awaiting approval</span>}</h3>
      <ApprovalSummary id={id} rule={info.rule} />
      <LimitsGrid id={id} rule={info.rule} />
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

/** Source clause, rule change and backtest side by side: what the reviewer needs to decide. */
function ApprovalSummary({ id, rule }: { id: string; rule: Json }) {
  const src = useLoad(() => api.ruleSource(id), [id, rule.rule_hash]);
  const imp = useLoad(() => api.impact(id, rule), [id, rule.rule_hash]);
  const [open, setOpen] = useState<string | null>(null);
  const r = src.data as Json | null;
  const i = imp.data as Json | null;
  return (
    <div className="triple">
      <section>
        <h4>1. Source clause</h4>
        {src.error && <p className="err">{src.error}</p>}
        {r?.clause && <p className="muted">{r.clause.id}{r.clause.page ? ` · page ${r.clause.page}` : ""}</p>}
        {r?.clause?.text ? <p className="clause-text">{r.clause.text}</p> : r && <p className="muted">Clause text is not shown for your role or label.</p>}
        {r?.clause?.text && <button onClick={() => setOpen(r.rule.when)}>Highlight in clause</button>}
      </section>
      <section>
        <h4>2. Rule change ({r?.rule.id} v{r?.rule.version})</h4>
        {r && <><p>{r.rule.rationale}</p>
          <ul className="conds">{splitConditions(r.rule.when).map((c) => <li key={c}><span>{plain(c)}</span></li>)}</ul>
          <pre className="json">{JSON.stringify({ when: r.rule.when, then: r.rule.action }, null, 2)}</pre></>}
      </section>
      <section>
        <h4>3. Backtest &amp; impact</h4>
        {i ? <><p><b>{i.fires}</b> of {i.records} records fire ({pct(i.fire_rate)})</p>
          {i.delta_vs_current && <p className="muted">vs current rule: {i.delta_vs_current.fires_delta >= 0 ? "+" : ""}{i.delta_vs_current.fires_delta} alerts</p>}
          {i.guardrail_flags.length > 0 && <p className="err">Guardrail flags: {i.guardrail_flags.join(", ")}</p>}
          <p className="muted">Pinned: engine <code>{i.engine_version}</code>, snapshot <code>{shortHash(i.snapshot_hash)}</code></p></> : <p className="muted">Loading…</p>}
      </section>
      {open !== null && r && <ClauseModal src={r} condition={open} onClose={() => setOpen(null)} />}
    </div>
  );
}

/** The clause behind a rule, with the quoted obligation text marked. */
function ClauseModal({ src, condition, onClose }: { src: Json; condition: string; onClose: () => void }) {
  const text: string = src.clause?.text ?? "";
  const span: string | null = src.span;
  const at = span ? text.indexOf(span) : -1;
  useEffect(() => {
    const k = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", k);
    return () => window.removeEventListener("keydown", k);
  }, [onClose]);
  return (
    <div className="modal-back" onClick={onClose}>
      <div className="modal" role="dialog" aria-modal="true" aria-label="Source clause" onClick={(e) => e.stopPropagation()}>
        <div className="modal-head"><h3>Source clause: {src.clause?.id}</h3><button onClick={onClose}>Close</button></div>
        <div className="split">
          <div>
            <p className="muted">{src.clause?.circular_id}{src.clause?.page ? ` · page ${src.clause.page}` : ""}</p>
            <h4>Rule condition</h4>
            <pre className="json">{condition}</pre>
            <h4>In plain words</h4>
            <ul className="conds">{splitConditions(condition).map((c) => <li key={c}><span>{plain(c)}</span></li>)}</ul>
          </div>
          <div>
            <h4>Clause text (the quoted obligation is marked)</h4>
            <p className="clause-text">
              {at >= 0 ? <>{text.slice(0, at)}<mark>{span}</mark>{text.slice(at + (span as string).length)}</> : text}
            </p>
            <p className="muted">The page image of the circular is not shown here; this is the text extracted from it.</p>
          </div>
        </div>
      </div>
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
        <ol className="timeline">{(a.events as Json[]).map((e, i) => {
          const kind = String(e.actor).startsWith("agent:") || String(e.actor).startsWith("model") ? "ai"
            : String(e.actor).startsWith("svc:") || String(e.actor).endsWith("-service") ? "code" : "human";
          return (
            <li key={i} className={`tl ${kind}`}>
              <span className="tl-icon" aria-hidden="true">{kind === "ai" ? "AI" : kind === "code" ? "</>" : "H"}</span>
              <div className="tl-body">
                <div className="tl-head"><b>{e.action}</b> <span className={`chip ${kind}`}>{e.actor}</span><span className="tl-ts">{e.ts}</span></div>
                <div className="muted"><code>{e.object_ref}</code></div>
              </div>
            </li>);
        })}</ol>
      </div>)}
    </Show>
  );
}
