---
name: decision
description: Propose a technology, library, pattern or semantics decision for owner approval, with options and trade-offs. Use before adopting anything not already approved in Master Context section 3.
argument-hint: "[the question to decide]"
---

Decision needed: **$ARGUMENTS**

1. Check Master Context section 3 (grep "## 3. Approved Decisions") and `docs/adr/`: if already decided, say so and stop.
2. Present 2 to 4 real options. For each: what it is, licence (verify from the official repository; if you cannot,
   mark it unverified), maintenance status, fit with the invariants, security impact, effort, lock-in.
3. Recommend one with the reason and the trade-off being accepted.
4. Draft `docs/adr/NNNN-<slug>.md` (status: Proposed) with context, options, decision, consequences.
5. STOP. Do not implement until the owner replies "approved". Then set the ADR status to Accepted.
