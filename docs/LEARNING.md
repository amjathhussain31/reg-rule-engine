# Learning log

One entry per task, written by Claude BEFORE the build (why, alternatives, plan) and finished AFTER it (what happened,
2 teach-back questions with answers). Plain words. Newest first. The owner reads this after the fact; if something
does not make sense, say so and it gets rewritten.

Entry format:

    ## <task id> <title> (<date>)
    **What and why.** ...
    **Alternatives.** ...
    **Plan.** files, interfaces, tests that prove it
    **What happened.** (after the build)
    **Teach-back.**
    1. Question? Answer.
    2. Question? Answer.

---

## P1.3 Postgres Registry, core (2026-12-10)
**What and why.** The `Registry` is the place where every artefact of a case is stored: circulars, clauses,
obligations, mappings, rule versions, backtest results, approval packs, approvals and deployments. Until now only an
in-memory fake existed. The real one stores them in PostgreSQL, so that lineage ("which clause led to this rule, who
approved it, where was it deployed") survives restarts and can be queried (invariant 3), rule versions can never be
edited after the fact (invariant 6), and a backtest result stays tied to the exact rule and data it was run on
(invariant 5).
**Alternatives.** (a) Keep only the fake: no durability, so no real lineage. (b) An ORM (SQLAlchemy models): more code
and magic, and the schema is already written as plain SQL migrations that the P1.2 review hardened. (c) Plain
`psycopg` with explicit SQL, one transaction per call (chosen): every constraint and trigger of P1.2 stays visible and
testable. One suite, `Icd1Suite`, runs against both the fake and the real registry, so they cannot drift apart.
**Plan.** `services/registry/postgres.py` implements the protocol. Every call is one transaction under READ COMMITTED
(a trigger insists on it). Numbers inside jsonb are read back as `Decimal`, never float. A stored rule is re-hashed on
every read, so content edited behind the registry's back is refused. Labels are a graph walked by a recursive query.
Database errors are translated into the contract's error types without echoing the data.
**What happened.** Built, and two reviews (security, guardian) found real problems that were fixed: the database
password could be logged by the connection pool, a read could show a lower label than the data deserves, and several
"already stored" cases silently kept old facts. Each fix has a test that runs on both the fake and Postgres.
**Teach-back.**
1. Why is a stored rule re-hashed every time it is read? Because the table owner can edit rows with the triggers
   switched off; the hash is what the approval was bound to (invariant 4 and 6), so content that no longer matches its
   hash must be refused, not served.
2. Why does an obligation read show the label of its circular and not only its own? The obligation carries the
   circular's verbatim text; if the circular is RESTRICTED, the text is too. Anything that sends it to a model must see
   RESTRICTED (the rule "restricted data never reaches any model").
