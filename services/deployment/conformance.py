"""Conformance kit (P6.5, spec 6.8): an engine adapter may be enabled only if, for every rule it accepts, its engine
fires on exactly the rows the reference evaluator fires on, over seeded data with the deliberate edge rows. Rules it
cannot express must come back `Unsupported` (counted, never approximated)."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from data.generator import generate
from services.rules.dsl.evaluate import evaluate_rule
from services.rules.dsl.fuzz import Fuzzer
from services.rules.dsl.schema import validate_rule

from .engine import EngineArtifact, Unsupported


@dataclass
class ConformanceReport:
    rules: int = 0
    unsupported: int = 0
    mismatches: list[tuple[str, int]] = field(default_factory=list)   # (rule id, rows that differ)

    @property
    def ok(self) -> bool:
        return not self.mismatches and self.rules > self.unsupported


def run(adapter, engine_eval: Callable[[EngineArtifact, list[dict]], dict[str, bool]], *, seed: int = 7,
        n_rules: int = 60, n_records: int = 1500, extra_rules: list[dict] | None = None) -> ConformanceReport:
    records = generate(n_records, seed=seed)
    fz = Fuzzer(seed)
    rules = list(extra_rules or [])
    i = 0
    while len(rules) < n_rules + len(extra_rules or []) and i < n_rules * 20:
        cand = fz.rule(i)
        i += 1
        try:
            validate_rule(cand)
        except ValueError:
            continue
        rules.append(cand)
    rep = ConformanceReport()
    for rule in rules:
        rep.rules += 1
        try:
            art = adapter.translate(rule)
        except Unsupported:
            rep.unsupported += 1
            continue
        want = evaluate_rule(validate_rule(rule), records)
        got = engine_eval(art, records)
        diff = sum(1 for k in want if want[k] != got.get(k))
        if diff:
            rep.mismatches.append((rule["id"], diff))
    return rep
