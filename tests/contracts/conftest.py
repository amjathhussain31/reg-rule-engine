"""Contract-test fixtures: the same ICD-1 suite runs against the fake and, with DATABASE_URL set, the real Registry."""
import pytest

from services.contracts.fakes.registry import InMemoryRegistry
from tests.db.conftest import db, pg_url, schema  # noqa: F401  (fixtures: migrated throwaway schema)


@pytest.fixture(params=["fake", "postgres"])
def registry(request):
    if request.param == "fake":
        yield InMemoryRegistry()
        return
    from services.registry.postgres import PostgresRegistry
    request.getfixturevalue("db")  # skips without DATABASE_URL; runs the migrations in a fresh schema
    reg = PostgresRegistry(request.getfixturevalue("pg_url"), schema=request.getfixturevalue("schema"))
    try:
        yield reg
    finally:
        reg.close()
