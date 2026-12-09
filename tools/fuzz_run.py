"""Differential fuzz CLI.  Usage: python tools/fuzz_run.py SEED N_RULES N_RECORDS

Generates random rules and synthetic data, runs the SQL and Python evaluators on each, and reports
disagreements. Exit status 1 if any disagreement is found.
"""
from __future__ import annotations

import sys
import time
from collections import Counter

from data.generator import generate
from services.rules.dsl.differential import diff_rule, load_connection, run_sql
from services.rules.dsl.fuzz import Fuzzer
from services.rules.dsl.schema import validate_rule


def main(seed: int, n_rules: int, n_records: int) -> int:
    records = generate(n_records, seed=seed)
    con = load_connection(records)
    fuzzer = Fuzzer(seed)
    valid = rejected = with_agg = nonconstant = 0
    reasons: Counter[str] = Counter()
    failures = []
    t0 = time.time()
    for i in range(n_rules):
        rule = fuzzer.rule(i)
        try:
            compiled = validate_rule(rule)
        except ValueError as e:
            rejected += 1
            reasons[str(e).splitlines()[0][:70]] += 1
            continue
        valid += 1
        with_agg += bool(rule.get("aggregate"))
        mismatches = diff_rule(compiled, records, con)
        fired = sum(run_sql(compiled, con).values())
        nonconstant += 0 < fired < n_records
        if mismatches:
            failures.append((rule, mismatches[:3]))
    print(f"seed={seed} valid={valid} rejected={rejected} with_aggregate={with_agg} "
          f"nonconstant={nonconstant} seconds={time.time() - t0:.1f}")
    if reasons:
        print("rejections:", reasons.most_common(3))
    print(f"DISAGREEMENTS: {len(failures)}")
    for rule, mm in failures[:3]:
        print(" when:", rule["when"], "| aggregate:", rule.get("aggregate"), "\n  ", mm)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main(int(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3])))
