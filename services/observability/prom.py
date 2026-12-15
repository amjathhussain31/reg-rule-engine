"""Prometheus text exposition (format 0.0.4), written by hand: no exporter dependency (P3.5 decision).

Only counts, sums and states are exposed. Label values come from a fixed vocabulary (outcome, task, data class, model,
provider, state): never a case id, rule id, user or any text from a document.
"""
from __future__ import annotations

import re

_NAME = re.compile(r"[^a-zA-Z0-9_]")


def _label(v: object) -> str:
    return str(v).replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")


def sample(name: str, value: float | int, labels: dict[str, object] | None = None) -> str:
    lab = ""
    if labels:
        lab = "{" + ",".join(f'{_NAME.sub("_", k)}="{_label(v)}"' for k, v in sorted(labels.items())) + "}"
    return f"{name}{lab} {value}"


def render(families: list[tuple[str, str, str, list[tuple[dict, float | int]]]]) -> str:
    """families: (name, type, help, [(labels, value)])."""
    out: list[str] = []
    for name, kind, help_, points in families:
        out += [f"# HELP {name} {help_}", f"# TYPE {name} {kind}"]
        out += [sample(name, v, lab) for lab, v in points]
    return "\n".join(out) + "\n"


def from_snapshot(rows: list[dict]) -> list[tuple[str, str, str, list[tuple[dict, float | int]]]]:
    """Gateway OpenTelemetry snapshot (`Telemetry.snapshot`) -> Prometheus families.
    gateway.requests -> gateway_requests_total; gateway.tokens -> gateway_tokens_total;
    gateway.latency (histogram: count and sum only) -> gateway_latency_ms_count / _sum."""
    fam: dict[str, tuple[str, str, list]] = {}

    def add(name, kind, help_, lab, v):
        fam.setdefault(name, (kind, help_, []))[2].append((lab, v))
    for r in rows:
        base = _NAME.sub("_", r["name"])
        if "value" in r:
            add(base + "_total", "counter", f"{r['name']} (count)", r["attributes"], r["value"])
        else:
            add(base + "_ms_count", "counter", f"{r['name']} observations", r["attributes"], r["count"])
            add(base + "_ms_sum", "counter", f"{r['name']} total milliseconds", r["attributes"], r["sum"])
    return [(n, k, h, pts) for n, (k, h, pts) in sorted(fam.items())]
