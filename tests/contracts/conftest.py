"""Contract-test fixtures. P1.3 adds the "postgres" param so the real Registry runs the same suite (27.7)."""
import pytest

from services.contracts.fakes.registry import InMemoryRegistry


@pytest.fixture(params=["fake"])
def registry(request):
    if request.param == "fake":
        return InMemoryRegistry()
    raise AssertionError(request.param)  # pragma: no cover
