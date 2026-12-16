# Run the whole application

What this runs: the API and console, the model gateway, the case workers, the deployment zone (with the traffic feed),
the governance and monitor workers, Temporal, OPA, Postgres, Keycloak, Prometheus, Grafana and the metrics exporter.
For the small one-command demo see `docs/RUN_LOCAL.md`; this guide is the full application with real logins.

## Prerequisites (once)
- Windows + WSL2 Ubuntu, Docker Desktop with WSL integration. **Keep several GB free on the Windows `C:` drive**: when it
  is full Docker Desktop stops (it has done so twice) and `docker` crashes with a bus error.
- Python 3.12 venv in the repo (`.venv`, see `docs/RUN_LOCAL.md`) and OPA 1.23.1 in `~/.local/bin` for the tests.
- Node 22 in WSL (only to build the console once): `which node` must print `/usr/bin/node`, not a `/mnt/c/...` path.
- Your git-ignored `.env` in the repo root with these NAMES set (values are yours; nothing here prints them):
  `POSTGRES_PASSWORD` (optional, has a dev default), `GRAFANA_ADMIN_PASSWORD` (required, no default),
  `KEYCLOAK_ADMIN_PASSWORD` (optional, dev default), `KC_REQUESTER_PASSWORD`, `KC_APPROVER1_PASSWORD`,
  `KC_APPROVER2_PASSWORD` (14+ characters each), optionally `KC_AUDITOR_PASSWORD` (creates the user `auditor1`, the
  only login that can read the **Audit** tab: approvers get 403 there by design), and `LLM_API_KEY` for real models.
- An authenticator app on your phone (Google Authenticator, Microsoft Authenticator, Aegis, ...) for the approvers.

## Start and stop
```
make run                       # real models (Groq), Keycloak login        (about 2 minutes when images exist)
make run MODELS=scripted       # fixed model answers instead of a model: demo only, no quota used
make run AUTH=dev              # bearer tokens for terminal tools (tools/run_case.py, tools/run_rollout.py)
make stop                      # stops every container; data (Postgres, Keycloak, Temporal) is kept
```
`make run` checks Docker and your settings (names only), builds the console if needed, generates the local keys under
`.run/` (git-ignored), builds the image, starts everything, waits for each service and creates the three Keycloak users.
It is safe to run again. To wipe all data: `docker compose --profile app --profile scripted down -v` (deletes cases,
audit log, users: only when you want a clean slate).

**Real models and the free tier:** Groq's free tier allows 100 requests per day on the strong model. One e-mandate
circular needs roughly 20-30 requests now (the mapper makes no call when no policy matched). If the limit is used up,
cases retry for ~14 minutes and then fail; use `MODELS=scripted` or wait for the daily reset. Use a NEW circular id for
every run (data labels only go up, so an id reused after a labelling change stays stale).

## Where things are
| What | Where | Sign in |
|---|---|---|
| Console (approval UI) | http://localhost:8000/ | Keycloak: `requester`, `approver1`, `approver2` |
| Temporal UI | http://localhost:8233 | none (local) |
| Grafana | http://localhost:3000, dashboard "Rule engine: overview" | `admin` / your `GRAFANA_ADMIN_PASSWORD` |
| Prometheus | http://localhost:9090 (Alerts tab) | none |
| Keycloak admin | http://localhost:8080 | `admin` / your `KEYCLOAK_ADMIN_PASSWORD` |
| Gateway metrics, exporter | http://localhost:8001/metrics (exporter is internal, scraped by Prometheus) | none |

## Walkthrough
Each step says what you should see. **[T]** = checked from a terminal on 2026-12-15 (see the report at the end);
**[B]** = needs a browser.

1. **First sign-in and authenticator setup [B].** The spec requires MFA for the approver role (Master Context: "MFA is
   required for the Approver role"), so approvers keep it; the requester signs in with a password only. Open
   **http://localhost:8000/** (use `localhost`, not `127.0.0.1`: the login only allows that address), press "Sign in
   with Keycloak" and sign in as `approver1` with `KC_APPROVER1_PASSWORD`. Keycloak shows "Mobile Authenticator
   Setup":
   1. On your phone open Google Authenticator (or Microsoft Authenticator, FreeOTP), tap **+** -> **Scan a QR code**
      and scan the code on the screen. No camera: click "Unable to scan?" and type the key by hand (time-based, 6 digits).
   2. Type the 6-digit code the app shows into "One-time code", give the device any name ("my phone"), press Submit.
   3. Keycloak returns you to the console, which may say "needs one of the roles ...": that is expected. A session made
      while enrolling has no one-time code in it, so the API (correctly) gives no approver role. Press "Sign in with
      Keycloak" again: it now asks for the password and then the CURRENT 6-digit code (wait for a new code: the one
      you just used cannot be reused), and you are in as approver.
   **Phone app trouble:** if the QR will not scan or the app crashes, do not use the QR. Click "Unable to scan?"
   and type the key into the app by hand (choose "enter a setup key", type: time based). Any TOTP app works
   (Google Authenticator, Aegis, FreeOTP, 1Password, Bitwarden, Authy). Scan from a normal-size, un-zoomed window.
   Do the same for `approver2`; each approver account gets its own entry in the app. The API accepts the approver
   role only for tokens that show a one-time code (`amr` contains `otp`): without it you can read but not approve.
   If a user's app entry is lost: `docker compose --profile app run --rm keycloak-users python tools/keycloak_users.py --reset`
   recreates the three users (passwords from `.env`) and they enrol again.
   **Production setting:** MFA stays mandatory for approvers; use a hardware key or an organisation-managed TOTP policy
   (Keycloak admin -> Authentication -> Policies -> OTP Policy) and do not make it optional for any role that can approve.
2. **Submit the circular as the requester [B].** Sign in as `requester`. In "Submit a circular" enter circular id
   `emandate-2026-a` and case id `case-a`, choose `samples/rbi/emandate-framework-2026.pdf`, press Submit. You should see
   "Submitted: case case-a is Received". (Terminal alternative with `AUTH=dev`:
   `python tools/run_case.py samples/rbi/emandate-framework-2026.pdf --case case-a --circular emandate-2026-a`. [T])
3. **Watch the case in Temporal [B].** http://localhost:8233 -> workflow `case-case-a`: its history shows ingestion,
   applicability, extraction, mapping, authoring, validation, backtest, pack. With real models this takes a few minutes
   (about 3 on a good day); with `MODELS=scripted` about 3 seconds. [T]
4. **Review the case as `approver1` [B].** Refresh the queue; open `case-a` once it is `PendingApproval`. Tabs:
   Evidence (pack, risk tier, guardrail flags), Lineage (clause -> obligation -> rule), Impact (backtest: fires out of
   records, pinned to rule hash, snapshot hash, engine version), Diff, Obligations (each with its verbatim source
   span), Decision, Rollout, Audit (chain verified). Read at least the obligations and the impact. With real models the
   drafted rule can miss an exception (the 8(b) higher limit): that is what the human review is for.
5. **Approve as approver 1, see the requester refused [B][T].** As `requester` open Decision and press Approve: the
   server answers 403 (maker-checker: requester cannot decide their own case). Sign in as `approver1`, Decision ->
   Approve. The case becomes `Approved`; the console shows only a token REFERENCE, never a signed token.
6. **Second approver grants canary and live [B][T].** Sign in as `approver2`, open the case, Decision -> Release:
   "Grant canary authority", then "Grant live authority". The high-risk tier needs 2 distinct approvers; a message tells
   you the number. If `approver1` presses these, it fails ("needs 2 distinct approvers, has 1").
7. **Start the rollout and watch the stages [B][T].** Still as `approver2`: "Start rollout". Rollout tab: state
   running, stage shadow -> canary-1 -> canary-10 -> canary-50 -> live. Each stage dwells 30 seconds (`ROLLOUT_PLAN=local`;
   `ROLLOUT_PLAN=spec` is the production plan: 24 h shadow, 6/12/24 h canaries). Temporal: workflow `rollout-case-a`.
   Grafana: audit events grow, `Rollouts halted` stays 0, gateway panels move when models are called.
8. **See the monitor halt a bad canary by itself [T].** Start a second case, then while its rollout is in canary-10 run
   `make feed-spike` (synthetic traffic drifts). Within ~20 seconds the Rollout tab shows halted/rolled_back with
   `alert rate 0.7261 outside [0.0395, 0.0658]`; Prometheus Alerts shows `RolloutHalted` firing; Grafana
   "Rollouts halted or rolled back" turns red. Nothing resumes by itself; only an approver can press Resume.
   Terminal version (`AUTH=dev`): `PYTHONPATH=. python tools/run_rollout.py <case> --spike-at canary-10`.
   `make feed-normal` restores normal traffic.
9. **Roll back a live rule by hand [B].** After a rollout completes, Rollout tab -> "Roll back" (approver). A verified
   rollback workflow runs (`rollback-case-a` in Temporal) and the audit tab shows `deploy.rolled_back`. Limit: this needs
   the API process that started the rollout (it keeps the spec in memory); after an API restart only halt/resume work.
10. **Upload the UPI Lite circular and see it superseded [T].** As `requester`, circular id `upilite-2026-a`, case id
    `case-b`, file `samples/rbi/upi-lite-offline-amendment-2024.pdf`. The case ends `NotApplicable`
    with status `subsumed`, parent `CO.DPSS.POLC.No.S1264/02-14-003/2021-2022`, no obligations and no rule, decided by
    rules with no model call.
11. **Audit and metrics [B][T].** Audit tab of any case: every step, `chain verified`. Grafana: "Audit chain" VERIFIED.

## See every step and its output (trace tool)
After any case has run (real or scripted models), print all steps with the real data of each one:
```
python tools/trace_case.py            # newest case
python tools/trace_case.py case-1     # a named case
python tools/trace_case.py case-1 --full    # complete texts, every mapping and audit event, the whole rule JSON
```
It needs only the running stack (it reads Postgres and Temporal through `docker compose exec`), whatever the sign-in
mode is. Sections: 1 submission, 2 Temporal timeline (seconds per activity), 3 obligations with verbatim spans,
4 policy mapping, 5 the drafted rule, 6 backtest, 7 evidence pack, 8 approvals, 9 deployment and rollout events,
10 audit trail. Each section says whether a language model or plain code produced it. Real models show up as long
`extract_obligations` / `author_rule` times (tens of seconds); scripted answers take well under a second.

## What the walkthrough proves, and what it does not
Proven by the steps: lineage and grounding, maker-checker, approval bound to the rule hash, two distinct approvers for
canary/live, signed tokens verified in a separate deployment process that holds only the public key, monitor-driven halt
and verified rollback, nothing resumes without a human, audit chain, metrics and alerts.
Not covered: the production rollout plan (`ROLLOUT_PLAN=spec` is untried), a real bank engine (the sandbox engine is the
target in release 1), real policies (none supplied: mapping finds no policy and says GAP), object storage (skipped),
Drools (skipped), per-service database roles, high availability, and email/pager delivery of alerts.

## Troubleshooting
| Symptom | Cause and fix |
|---|---|
| `docker` crashes with "bus error" / Docker Desktop says "Disk full" | the Windows `C:` drive is full. Free space, restart Docker Desktop, `make run` again |
| `make run` stops at "settings" | it names the missing variable: add it to `.env` |
| Authenticator page says "internal server error" (`/ by zero` in the Keycloak log) | the realm's OTP policy was incomplete (digits/period 0): `make run` now repairs it; or run `keycloak_users.py --reset` as above |
| Console says 401 / approvals refused | approver token has no one-time code: finish the authenticator setup (step 1), sign out and in |
| "approval token is expired or not yet valid" | the WSL clock stepped backwards: `wsl --shutdown`, then on Windows `w32tm /resync` |
| Case stays in `ObligationsExtracted` / fails after ~14 min | model quota (Groq 100 requests/day): `MODELS=scripted` or wait |
| Case says `NoRuleDrafted` | the model judged the top obligations not expressible as a rule; use a new circular id and rerun |
| Console shows an old page | `make console` then reload (the API serves `console/dist`) |
| Something odd after a rebuild | `make stop && make run` |

## Temporal shows old workflows still "Running" or "Failed"

- A rollout that halted or rolled back stays **Running** on purpose: it waits for a human to resume or abandon it
  (invariant 7). Demo and test runs leave these behind. `make clean-workflows DRY=1` lists what would be ended;
  `make clean-workflows` terminates only test/demo ids (see `tools/clean_workflows.py`). Your own cases are never touched.
- A case **Failed** with `gateway 502 all_providers_failed` means the model provider refused every call (for Groq's
  free tier: the daily request limit). Wait for the quota, or run with `MODELS=scripted`, and submit the circular again
  under a new case id.
