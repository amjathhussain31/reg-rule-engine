"""Gateway resilience (P3.2): retry with jitter, a circuit breaker per model, and a response cache that is
partitioned by data class. None of this may widen the set of models a request is allowed to use: the policy check
(`eligible_models`) runs first, and everything here only decides how to walk that already-approved list.
"""
from __future__ import annotations

import asyncio
import random
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import TypeVar

from .adapters import ProviderError

T = TypeVar("T")


class CircuitBreaker:
    """closed -> (N consecutive failures) -> open -> (after `reset_s`) -> half-open: ONE trial call.
    A success closes it; a failure re-opens it. A non-retryable error (our own bad request) is not a health signal."""

    def __init__(self, failure_threshold: int = 5, reset_s: float = 30.0, clock: Callable[[], float] = time.monotonic):
        if failure_threshold < 1 or reset_s <= 0:
            raise ValueError("failure_threshold must be >= 1 and reset_s > 0")
        self.failure_threshold, self.reset_s, self._clock = failure_threshold, reset_s, clock
        self._failures = 0
        self._opened_at: float | None = None
        self._trial_in_flight = False

    @property
    def state(self) -> str:
        if self._opened_at is None:
            return "closed"
        if self._clock() - self._opened_at >= self.reset_s:
            return "half_open"
        return "open"

    def allow(self) -> bool:
        s = self.state
        if s == "closed":
            return True
        if s == "half_open" and not self._trial_in_flight:
            self._trial_in_flight = True  # exactly one probe call at a time
            return True
        return False

    def record_success(self) -> None:
        self._failures, self._opened_at, self._trial_in_flight = 0, None, False

    def record_failure(self) -> None:
        self._trial_in_flight = False
        self._failures += 1
        if self._opened_at is not None or self._failures >= self.failure_threshold:
            self._opened_at = self._clock()  # (re-)open

    def release_trial(self) -> None:
        """A half-open trial ended without telling us anything about health (non-retryable error)."""
        self._trial_in_flight = False


class ResponseCache:
    """Exact-match cache. The data class is part of the key AND the partition: a lookup can only ever see entries
    stored under the same class, so a PUBLIC prompt can never be answered from an INTERNAL entry or the reverse.
    RESTRICTED is never stored (the gateway denies it before it gets here; this is a second lock)."""

    def __init__(self, max_entries: int = 1024, ttl_s: float = 300.0, clock: Callable[[], float] = time.monotonic):
        self.max_entries, self.ttl_s, self._clock = max_entries, ttl_s, clock
        self._parts: dict[str, dict[tuple, tuple[float, str, dict]]] = {}

    def get(self, data_class: str, key: tuple) -> tuple[str, dict] | None:
        part = self._parts.get(data_class, {})
        hit = part.get(key)
        if hit is None:
            return None
        stored_at, content, usage = hit
        if self._clock() - stored_at > self.ttl_s:
            del part[key]
            return None
        return content, usage

    def put(self, data_class: str, key: tuple, content: str, usage: dict) -> None:
        if data_class == "restricted":
            return
        part = self._parts.setdefault(data_class, {})
        if len(part) >= self.max_entries and key not in part:
            part.pop(next(iter(part)))  # oldest first
        part[key] = (self._clock(), content, usage)

    def size(self, data_class: str | None = None) -> int:
        if data_class is not None:
            return len(self._parts.get(data_class, {}))
        return sum(len(p) for p in self._parts.values())


@dataclass
class Resilience:
    """Defaults keep the old behaviour (no retry, no cache) except the breaker, which is on."""
    retries: int = 0                      # extra attempts on the SAME model for retryable errors
    backoff_base_s: float = 0.2
    backoff_max_s: float = 5.0
    breaker_threshold: int = 5
    breaker_reset_s: float = 30.0
    cache: ResponseCache | None = None
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
    rand: Callable[[], float] = random.random
    clock: Callable[[], float] = time.monotonic
    breakers: dict[str, CircuitBreaker] = field(default_factory=dict)

    def breaker(self, model_id: str) -> CircuitBreaker:
        if model_id not in self.breakers:
            self.breakers[model_id] = CircuitBreaker(self.breaker_threshold, self.breaker_reset_s, self.clock)
        return self.breakers[model_id]

    def delay(self, attempt: int) -> float:
        """Full jitter: uniform in [0, min(max, base * 2^attempt)]."""
        return self.rand() * min(self.backoff_max_s, self.backoff_base_s * (2 ** attempt))

    async def call(self, model_id: str, fn: Callable[[], Awaitable[T]]) -> T:
        """Run `fn` under the model's breaker with retries. Raises ProviderError when the model must be skipped."""
        br = self.breaker(model_id)
        if not br.allow():
            raise ProviderError(f"{model_id}: circuit open", retryable=True)
        for attempt in range(self.retries + 1):
            try:
                result = await fn()
            except ProviderError as e:
                if not e.retryable:
                    br.release_trial()
                    raise
                if attempt == self.retries:
                    br.record_failure()
                    raise
                await self.sleep(self.delay(attempt))
            except BaseException:
                # anything else (bug, bad provider JSON, cancellation) must not leave a half-open trial stuck
                br.record_failure()
                raise
            else:
                br.record_success()
                return result
        raise AssertionError("unreachable")  # pragma: no cover

    def health(self) -> dict[str, str]:
        return {m: b.state for m, b in sorted(self.breakers.items())}
