"""P3.5: OpenTelemetry metrics and traces for the gateway (API + SDK only; owner decision 2026-12-11).

Nothing that could carry content is ever recorded: attributes are the outcome, task, data class, model id and
provider. Prompts, outputs, case ids and artefact ids stay out (case ids would make metric cardinality unbounded and
they are in the audit log anyway). No exporter package is installed: metrics are read with an in-process reader and
served as JSON at `/v1/metrics` (token required); spans go to whatever span processor the caller adds.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.trace import Status, StatusCode

ALLOWED_ATTRS = frozenset({"outcome", "task", "data_class", "model", "provider"})


@dataclass
class Telemetry:
    reader: InMemoryMetricReader = field(default_factory=InMemoryMetricReader)
    tracer_provider: TracerProvider = field(default_factory=TracerProvider)

    def __post_init__(self) -> None:
        # private providers: never the global ones, so tests and several apps do not share state
        self.meter_provider = MeterProvider(metric_readers=[self.reader])
        meter = self.meter_provider.get_meter("regengine.gateway")
        self.requests = meter.create_counter("gateway.requests", unit="1", description="chat requests by outcome")
        self.tokens = meter.create_counter("gateway.tokens", unit="1", description="provider tokens spent")
        self.latency = meter.create_histogram("gateway.latency", unit="ms", description="request latency")
        self.tracer = self.tracer_provider.get_tracer("regengine.gateway")

    @staticmethod
    def _attrs(**kw) -> dict[str, str]:
        out = {k: str(v) for k, v in kw.items() if v not in (None, "")}
        assert set(out) <= ALLOWED_ATTRS, f"telemetry attribute not allowed: {set(out) - ALLOWED_ATTRS}"
        return out

    def record(self, *, outcome: str, task: str, data_class: str | None, model: str | None, provider: str | None,
               latency_ms: int, tokens: int) -> None:
        a = self._attrs(outcome=outcome, task=task, data_class=data_class, model=model, provider=provider)
        self.requests.add(1, a)
        self.latency.record(latency_ms, a)
        if tokens:
            self.tokens.add(tokens, a)

    def span(self, name: str):
        return self.tracer.start_as_current_span(name)

    @staticmethod
    def end_span(span, *, outcome: str, **kw) -> None:
        for k, v in Telemetry._attrs(outcome=outcome, **kw).items():
            span.set_attribute(f"gateway.{k}", v)
        span.set_status(Status(StatusCode.OK if outcome == "ok" else StatusCode.ERROR))

    def snapshot(self) -> list[dict]:
        """Metric points as plain JSON (sums and histogram counts/sums), for `/v1/metrics`."""
        data = self.reader.get_metrics_data()
        out: list[dict] = []
        for rm in (data.resource_metrics if data else []):
            for sm in rm.scope_metrics:
                for m in sm.metrics:
                    for p in m.data.data_points:
                        row = {"name": m.name, "attributes": dict(p.attributes)}
                        if hasattr(p, "value"):
                            row["value"] = p.value
                        else:
                            row["count"], row["sum"] = p.count, p.sum
                        out.append(row)
        return sorted(out, key=lambda r: (r["name"], sorted(r["attributes"].items())))
