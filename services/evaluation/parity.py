"""Parity harness skeleton (P3.6, spec 9): run one task set against each model family and write a comparable report.

The harness never talks to a provider. It calls a `GatewayClient`, so every call is subject to the gateway's policy
and audit; to aim at one model family it excludes all the others with `exclude_families`. The report stores case ids,
verdicts, error classes, latencies and HASHES of outputs, never prompt or answer text (reports may be shared more
widely than the data they were computed from). Case inputs are artefact ids with labels that the gateway checks, so a
case over RESTRICTED data records `PolicyViolation` for every model, which is the correct and expected result.
"""
from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from services.contracts import errors
from services.contracts.protocols import GatewayClient


@dataclass(frozen=True)
class ParityCase:
    id: str
    task: str
    input_artifacts: tuple[str, ...]
    messages: tuple[dict, ...]
    check: Callable[[str], bool]  # pure verdict on the answer text, e.g. valid JSON with the expected keys


@dataclass(frozen=True)
class CaseOutcome:
    case_id: str
    family: str
    verdict: str            # "pass" | "fail" | "error"
    error: str | None       # exception class name when verdict == "error"
    model_used: str | None
    latency_ms: int
    output_hash: str | None


@dataclass
class ParityReport:
    families: list[str]
    outcomes: list[CaseOutcome] = field(default_factory=list)

    def summary(self) -> dict[str, dict]:
        out = {}
        for fam in self.families:
            rows = [o for o in self.outcomes if o.family == fam]
            out[fam] = {"cases": len(rows), "pass": sum(o.verdict == "pass" for o in rows),
                        "fail": sum(o.verdict == "fail" for o in rows),
                        "error": sum(o.verdict == "error" for o in rows),
                        "pass_rate": round(sum(o.verdict == "pass" for o in rows) / len(rows), 4) if rows else None}
        return out

    def disagreements(self) -> list[str]:
        """Case ids where families do not all reach the same verdict (the ones a human should look at)."""
        by_case: dict[str, set[str]] = {}
        for o in self.outcomes:
            by_case.setdefault(o.case_id, set()).add(o.verdict)
        return sorted(c for c, v in by_case.items() if len(v) > 1)

    def to_json(self, *, with_latency: bool = True) -> str:
        rows = [{**o.__dict__, **({} if with_latency else {"latency_ms": None})} for o in self.outcomes]
        body = {"families": self.families, "summary": self.summary(), "disagreements": self.disagreements(),
                "outcomes": rows}
        return json.dumps(body, indent=2, sort_keys=True)

    def content_hash(self) -> str:
        """Hash without latencies: two runs that behave identically give the same hash."""
        return "sha256:" + hashlib.sha256(self.to_json(with_latency=False).encode()).hexdigest()

    def to_markdown(self) -> str:
        lines = ["# Model parity report", "",
                 "| family | cases | pass | fail | error | pass rate |", "|---|---|---|---|---|---|"]
        for fam, s in self.summary().items():
            lines.append(f"| {fam} | {s['cases']} | {s['pass']} | {s['fail']} | {s['error']} | {s['pass_rate']} |")
        lines += ["", f"Cases where families disagree: {', '.join(self.disagreements()) or 'none'}", "",
                  f"Report hash (latency excluded): `{self.content_hash()}`"]
        return "\n".join(lines) + "\n"

    def write(self, directory: Path) -> tuple[Path, Path]:
        directory.mkdir(parents=True, exist_ok=True)
        j, m = directory / "parity.json", directory / "parity.md"
        j.write_text(self.to_json())
        m.write_text(self.to_markdown())
        return j, m


def run_parity(client: GatewayClient, cases: Sequence[ParityCase], families: Sequence[str],
               *, clock: Callable[[], float] = time.monotonic) -> ParityReport:
    """Every case against every family. `families` are the gateway's family names; the call for family F excludes
    all the others, so only F's approved models can answer (and if none is allowed the case records an error)."""
    if len(set(families)) != len(families) or len(families) < 2:
        raise ValueError("give at least two distinct families to compare")
    report = ParityReport(list(families))
    for case in cases:
        for fam in families:
            others = [f for f in families if f != fam]
            t0 = clock()
            try:
                res = client.chat(case.task, case.input_artifacts, case.messages, exclude_families=others)
            except errors.ContractError as e:
                report.outcomes.append(CaseOutcome(case.id, fam, "error", type(e).__name__, None,
                                                   int((clock() - t0) * 1000), None))
                continue
            try:
                ok = bool(case.check(res.content))
            except Exception:  # noqa: BLE001 - a crashing check is a failed answer, not a crashed run
                ok = False
            report.outcomes.append(CaseOutcome(
                case.id, fam, "pass" if ok else "fail", None, res.model_used, int((clock() - t0) * 1000),
                "sha256:" + hashlib.sha256(res.content.encode()).hexdigest()))
    return report
