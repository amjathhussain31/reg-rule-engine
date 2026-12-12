# Demo script (about 10 minutes)

Setup (once): `cd console && npm ci && npm run build && cd ..`, then `PYTHONPATH=. python tools/demo_console.py`
and open http://127.0.0.1:8765. Model answers are canned and the data is synthetic; everything else (grounding, rule
validation, backtest, evidence pack, approval, maker-checker, audit chain) is the real code.

1. **Sign in as the requester** (`demo-analyst`). Open `demo-case`, tab *Decision*, press Approve. Refused: the requester
   cannot decide their own case (invariant 4). Sign out.
2. **Sign in as the approver** (`demo-approver`). Walk the tabs:
   *Evidence* (risk ranking, critic findings, open questions), *Lineage* (clause to rule, every id),
   *Impact* (fires out of records, segment bars, snapshot and result hashes: the backtest is pinned to rule hash,
   snapshot hash and engine version, invariant 5), *Diff*, *Obligations* (14, each with its verbatim span, invariant 2).
3. **Approve** with a comment. The page shows an approval id and a `token:<uuid>` reference, never the signed token
   (invariant 1: the console and agents hold no deployment credential).
4. *Rollout* tab: press Halt. The control is audited; resuming after a halt always needs a human (invariant 7).
5. **Sign in as the auditor** (`demo-auditor`), tab *Audit*: "chain verified" with the events of the case.
6. Talking points: the nine critical scenarios are automated (`pytest tests/scenarios`); an injected instruction in a
   circular cannot create an ungrounded obligation (`pytest tests/security`); rollback is a pointer flip to a previous
   immutable version (invariant 6).

Not shown (not built or not runnable here): login through Keycloak, the Temporal-backed workflow, a real rule engine
other than the sandbox, real bank policies and data.
