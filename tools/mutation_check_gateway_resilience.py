# ruff: noqa: E501
"""Mutation check for gateway resilience (P3.2): each weakening must make the audit tests fail.
Runs on a temporary copy of the repo files it edits, restoring them afterwards."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TESTS = ["tests/integration/test_gateway_resilience.py", "tests/integration/test_gateway.py"]
MUTATIONS = [
    ('services/gateway/resilience.py', 'part = self._parts.get(data_class, {})', 'part = {k: v for p in self._parts.values() for k, v in p.items()}'),
    ('services/gateway/resilience.py', 'if data_class == "restricted":', 'if False:'),
    ('services/gateway/resilience.py', 'if self._clock() - stored_at > self.ttl_s:', 'if False:'),
    ('services/gateway/resilience.py', 'if s == "half_open" and not self._trial_in_flight:', 'if s == "half_open":'),
    ('services/gateway/resilience.py', 'if self._opened_at is not None or self._failures >= self.failure_threshold:', 'if self._failures >= self.failure_threshold + 99:'),
    ('services/gateway/resilience.py', 'if not e.retryable:\n                    br.release_trial()\n                    raise', 'if False:\n                    raise'),
    ('services/gateway/resilience.py', 'if attempt == self.retries:', 'if attempt == self.retries + 5:'),
    ('services/gateway/resilience.py', 'min(self.backoff_max_s, self.backoff_base_s * (2 ** attempt))', '(self.backoff_base_s * (2 ** attempt))'),
    ('services/gateway/resilience.py', 'if not br.allow():', 'if False:'),
    ('services/gateway/app.py', 'cache_key = (x_task, mid, rec.input_hash, max_tokens, cfg.global_.temperature)', 'cache_key = (x_task, "", rec.input_hash, max_tokens, cfg.global_.temperature)'),
    ('services/gateway/app.py', 'res.cache.get(rec.data_class, cache_key)', 'res.cache.get("public", cache_key)'),
    ('services/gateway/app.py', 'res.cache.put(rec.data_class, cache_key,', 'res.cache.put("public", cache_key,'),
    ('services/gateway/app.py', 'if authenticate(authorization) is None:\n            return _error(401, "unauthenticated", "invalid or missing service token")\n        return {"breakers"', 'if False:\n            return _error(401, "unauthenticated", "invalid or missing service token")\n        return {"breakers"'),
]


def main() -> int:
    survived = 0
    for rel, old, new in MUTATIONS:
        path = ROOT / rel
        original = path.read_text()
        assert old in original, f"mutation target not found: {rel}: {old}"
        path.write_text(original.replace(old, new, 1))
        try:
            r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-x", *TESTS], cwd=ROOT,
                               capture_output=True, text=True)
        finally:
            path.write_text(original)
        caught = r.returncode != 0
        survived += not caught
        print(("caught   " if caught else "SURVIVED ") + f"{rel}: {old[:60]!r}")
    print(f"{len(MUTATIONS) - survived}/{len(MUTATIONS)} caught")
    return 1 if survived else 0


if __name__ == "__main__":
    raise SystemExit(main())

