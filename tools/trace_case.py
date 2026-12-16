"""Show every step of one case end to end, with the real output of each step.

    python tools/trace_case.py [case_id] [--full]

Reads the running stack (Postgres and Temporal through `docker compose exec`; no passwords, no API login), so it works
whatever the sign-in mode is. With no case id it takes the newest case. `--full` prints complete texts and the whole
rule instead of shortened ones. Each section says WHO produced it: deterministic code, or a language model.
"""

from __future__ import annotations

import json
import subprocess
import sys
import textwrap
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FULL = "--full" in sys.argv
ARGS = [a for a in sys.argv[1:] if not a.startswith("--")]


def sql(query: str, **params) -> list[dict]:
    """Run a SELECT and return rows as dicts (psql builds the JSON). Parameters are inlined as quoted literals."""
    for k, v in params.items():
        query = query.replace(f":{k}", "'" + str(v).replace("'", "''") + "'")
    wrapped = f"select coalesce(json_agg(t), '[]'::json) from ({query}) t"
    out = subprocess.run(
        [
            "docker",
            "compose",
            "exec",
            "-T",
            "postgres",
            "psql",
            "-U",
            "regengine",
            "-d",
            "regengine",
            "-At",
            "-c",
            wrapped,
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    if out.returncode != 0:
        sys.exit(f"database query failed: {out.stderr.strip()[:300]} (is the stack up? `make run`)")
    return json.loads(out.stdout.strip() or "[]")


def head(n: int, title: str, who: str, what: str) -> None:
    print("\n" + "=" * 100)
    print(f"STEP {n}: {title}")
    print(f"   produced by: {who}")
    print(textwrap.fill(what, 98, initial_indent="   ", subsequent_indent="   "))
    print("-" * 100)


def short(text: str, n: int = 160) -> str:
    text = " ".join(str(text).split())
    return text if FULL or len(text) <= n else text[: n - 3] + "..."


def main() -> int:
    cases = sql("select case_id, requested_by, author, created_at from case_record order by created_at desc")
    if not cases:
        sys.exit("no cases yet: submit a circular in the console first")
    case_id = ARGS[0] if ARGS else cases[0]["case_id"]
    case = next((c for c in cases if c["case_id"] == case_id), None)
    if case is None:
        sys.exit(f"unknown case {case_id!r}; known: {', '.join(c['case_id'] for c in cases[:8])}")
    print(
        f"CASE {case_id}   (all cases: {', '.join(c['case_id'] for c in cases[:6])}{' ...' if len(cases) > 6 else ''})"
    )

    # 1 ----------------------------------------------------------------------------------------------------------
    head(
        1,
        "Submission",
        "the analyst (a person) and the API",
        "The requester uploads the circular. The API stores the file by its content hash and starts a Temporal "
        "workflow named case-<id>. The requester can never approve this case (maker-checker).",
    )
    print(f"   requested by (stable user id): {case['requested_by']}")
    print(f"   rule author recorded as:       {case['author']}   (a service, never a person)")
    print(f"   created:                        {case['created_at']}")
    audit = sql(
        "select seq, ts, actor, action, object_ref, detail from audit_event where case_id = :c order by seq", c=case_id
    )
    circ_ids = sql(
        "select distinct c.circular_id, c.title, c.content_hash, c.supersedes, c.issued "
        "from circular c join clause cl on cl.circular_id = c.circular_id "
        "join obligation o on o.clause_id = cl.clause_id "
        "join mapping m on m.obligation_id = o.obligation_id where m.case_id = :c",
        c=case_id,
    )
    if circ_ids:
        c0 = circ_ids[0]
        print(f"   circular: {c0['circular_id']}  title: {short(c0.get('title') or '-', 90)}")
        print(f"   content hash: {c0['content_hash']}")

    # 2 ----------------------------------------------------------------------------------------------------------
    head(
        2,
        "Workflow timeline in Temporal",
        "Temporal (durable workflow) running our activities",
        "Each activity is one step below. Temporal records start, retries and results, so a crash resumes where it "
        "stopped. Open http://localhost:8233 and search workflow case-" + case_id + " to see the same.",
    )
    r = subprocess.run(
        [
            "docker",
            "compose",
            "exec",
            "-T",
            "temporal",
            "temporal",
            "workflow",
            "show",
            "--address",
            "temporal:7233",
            "-w",
            f"case-{case_id}",
            "--output",
            "json",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    try:
        events = json.loads(r.stdout).get("events", [])
    except ValueError:
        events = []
    sched, done = {}, []
    for e in events:
        t = datetime.fromisoformat(e["eventTime"].replace("Z", "+00:00"))
        if "activityTaskScheduledEventAttributes" in e:
            sched[e["eventId"]] = (e["activityTaskScheduledEventAttributes"]["activityType"]["name"], t)
        elif "activityTaskCompletedEventAttributes" in e:
            name, t0 = sched.get(e["activityTaskCompletedEventAttributes"]["scheduledEventId"], ("?", t))
            done.append((name, (t - t0).total_seconds()))
    if done:
        for name, secs in done:
            print(f"   {name:<24} {secs:7.1f} s")
        print(f"   workflow events: {len(events)}")
    else:
        print("   (no Temporal history found for this case)")

    # 3 ----------------------------------------------------------------------------------------------------------
    obs = sql(
        "select o.obligation_id, o.clause_id, o.modality, o.actor, o.action, o.threshold, o.deadline_days, "
        "o.automatable, o.span_text, o.span_hash from obligation o join mapping m on m.obligation_id = "
        "o.obligation_id where m.case_id = :c order by o.clause_id, o.obligation_id",
        c=case_id,
    )
    seen, uniq = set(), []
    for o in obs:
        if o["obligation_id"] not in seen:
            seen.add(o["obligation_id"])
            uniq.append(o)
    head(
        3,
        f"Obligations extracted ({len(uniq)})",
        "a LANGUAGE MODEL proposes them, deterministic code checks them",
        "The model reads the clauses and lists what the bank must do. Code then checks that every obligation's quote "
        "(span) appears word for word in the circular (check_grounding). An obligation with an invented quote is "
        "rejected and sent back for repair. That is why each one below carries its own source sentence.",
    )
    for o in uniq:
        thr = f" threshold={o['threshold']}" if o.get("threshold") else ""
        ddl = f" deadline={o['deadline_days']}d" if o.get("deadline_days") else ""
        print(f"   [{o['clause_id']}] {o['modality']:<10} actor={o['actor']}  automatable={o['automatable']}{thr}{ddl}")
        print(f'        span: "{short(o["span_text"], 200)}"')

    # 4 ----------------------------------------------------------------------------------------------------------
    maps = sql(
        "select mapping_id, obligation_id, verdict, explanation, rule_ids, required_fields, backtestable "
        "from mapping where case_id = :c order by obligation_id",
        c=case_id,
    )
    verdicts: dict[str, int] = {}
    for m in maps:
        verdicts[m["verdict"]] = verdicts.get(m["verdict"], 0) + 1
    head(
        4,
        f"Policy mapping ({len(maps)} mappings: {verdicts})",
        "deterministic code (a model only if policies were found)",
        "Each obligation is compared with the bank's own policies. With no matching policy the verdict is GAP and no "
        "model is called. Here there is no real policy corpus, so most are GAP. The last mapping(s) link the "
        "obligation to the drafted rule, completing the lineage.",
    )
    for m in maps[: (len(maps) if FULL else 6)]:
        print(
            f"   {m['obligation_id'][:30]:<30} {m['verdict']:<14} rules={m['rule_ids']} {short(m['explanation'], 80)}"
        )
    if len(maps) > 6 and not FULL:
        print(f"   ... {len(maps) - 6} more (use --full)")

    # 5 ----------------------------------------------------------------------------------------------------------
    rules = sql(
        "select rule_id, version, rule_hash, author, effective_date, body from rule_version where case_id = :c "
        "order by version",
        c=case_id,
    )
    head(
        5,
        "Rule drafted and validated",
        "a LANGUAGE MODEL drafts it; the COMPILER and linter judge it",
        "The author model writes ONE rule in the JSON DSL (no code, no free text actions). The compiler checks it, "
        "the linter looks for overlap, shadowing and unreachable conditions, and a critic model from a different "
        "family reviews it. The hash below is what a human later approves: the exact content.",
    )
    for rv in rules:
        b = rv["body"]
        print(f"   rule {rv['rule_id']} v{rv['version']}   hash {rv['rule_hash']}")
        print(f"   author: {rv['author']}   status: {b.get('status')}   dsl: {b.get('dsl_version')}")
        print(f"   WHEN : {short(json.dumps(b.get('when')), 400)}")
        print(f"   SCOPE: {short(json.dumps(b.get('scope')), 200)}")
        print(f"   ACTION: {json.dumps(b.get('action'))}")
        print(f"   rationale: {short(b.get('rationale', ''), 300)}")
        print(f"   provenance: {short(json.dumps(b.get('provenance')), 240)}")
        if FULL:
            print(json.dumps(b, indent=2))

    # 6 ----------------------------------------------------------------------------------------------------------
    imps = sql(
        "select impact_id, rule_hash, snapshot_id, snapshot_hash, engine_version, records, fires, fire_rate, "
        "result_hash, report from impact_report where case_id = :c",
        c=case_id,
    )
    head(
        6,
        "Backtest (impact report)",
        "deterministic code, no model",
        "The rule is run over a fixed historical snapshot. Result: how many records it would flag. It is pinned to "
        "(rule hash, snapshot hash, engine version), so rerunning gives the identical result hash. The monitor "
        "later compares live traffic with this fire rate.",
    )
    for i in imps:
        rep = i["report"]
        print(f"   records: {i['records']}   fires: {i['fires']}   fire rate: {i['fire_rate']}")
        print(f"   snapshot: {i['snapshot_id']}  ({i['snapshot_hash'][:23]}...)  synthetic: yes (no real data)")
        print(f"   engine version: {i['engine_version']}")
        print(f"   result hash: {i['result_hash']}")
        print(f"   guardrail flags: {rep.get('guardrail_flags')}")
        print(f"   delta vs current rule: {short(json.dumps(rep.get('delta_vs_current')), 200)}")
        segs = rep.get("by_segment") or []
        print(f"   segments: {len(segs)}   " + short(json.dumps(segs[:3]), 240))

    # 7 ----------------------------------------------------------------------------------------------------------
    packs = sql("select pack_id, body from approval_pack where case_id = :c", c=case_id)
    head(
        7,
        "Evidence pack for the approver",
        "deterministic code assembles it (critic notes come from a model)",
        "Everything the approver needs on one page: the rule, its diff against the previous version, the impact "
        "summary, the lineage clause -> obligation -> rule -> backtest, the risk rank and the critic's findings.",
    )
    for p in packs:
        b = p["body"]
        print(f"   pack: {p['pack_id']}   label: {b.get('label')}   risk rank: {b.get('risk_rank')}")
        print(f"   impact summary: {short(json.dumps(b.get('impact_summary')), 260)}")
        print(f"   diff vs previous: {short(json.dumps(b.get('diff')), 200)}")
        print(f"   critic findings: {short(json.dumps(b.get('critic_findings')), 300)}")
        print(f"   open questions: {short(json.dumps(b.get('open_questions')), 200)}")
        lin = b.get("lineage") or {}
        print("   lineage sizes: " + ", ".join(f"{k}={len(v) if isinstance(v, list) else v}" for k, v in lin.items()))

    # 8 ----------------------------------------------------------------------------------------------------------
    apps = sql(
        "select approver, decision, comment, decided_at, rule_hash from approval where case_id = :c "
        "order by decided_at",
        c=case_id,
    )
    head(
        8,
        "Human approval",
        "people (approver role, one-time code required)",
        "An approver decides on the exact rule hash. The server refuses the requester and the author. After the "
        "first approval, canary and live each need the required number of DISTINCT approvers (OPA says how many).",
    )
    for a in apps:
        print(f"   {a['decided_at']}  {a['decision']:<8} by {a['approver']}  comment={short(a['comment'] or '-', 60)}")
        print(f"        bound to rule hash {a['rule_hash'][:30]}...")
    if not apps:
        print("   (no decision yet)")

    # 9 ----------------------------------------------------------------------------------------------------------
    deps = sql(
        "select status, engine, deployed_at, artifact_id, approval_id from deployment where case_id = :c "
        "order by deployed_at",
        c=case_id,
    )
    head(
        9,
        "Deployment and rollout",
        "the deployment service (only place with engine access) and the rollout workflow",
        "A signed Ed25519 token (bound to the rule hash, single use, never shown) is checked by the deployment zone "
        "before anything is published. The rollout moves shadow -> canary 1% -> 10% -> 50% -> live, and the monitor "
        "halts and rolls back by itself on a breach.",
    )
    for d in deps:
        print(f"   {d['deployed_at']}  {d['status']:<10} engine={d['engine']}  artifact={short(d['artifact_id'], 40)}")
    roll = [a for a in audit if a["action"].startswith(("stage.rollout", "deploy."))]
    for a in roll:
        print(f"   audit #{a['seq']:<5} {a['actor'][:14]:<14} {a['action']:<34} {short(json.dumps(a['detail']), 70)}")

    # 10 ---------------------------------------------------------------------------------------------------------
    head(
        10,
        f"Audit trail ({len(audit)} events for this case)",
        "every service, appended to a hash chain",
        "Each event stores the hash of the one before it, so editing or deleting any event breaks the chain. The "
        "console's Audit tab (auditor role) and the Grafana panel 'Audit chain' verify it.",
    )
    for a in audit[: (len(audit) if FULL else 25)]:
        when, who = str(a["ts"])[11:19], a["actor"][:16]
        print(f"   #{a['seq']:<5} {when}  {who:<16} {a['action']:<32} {short(a['object_ref'] or '', 40)}")
    if len(audit) > 25 and not FULL:
        print(f"   ... {len(audit) - 25} more (use --full)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
