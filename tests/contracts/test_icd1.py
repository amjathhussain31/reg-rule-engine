from services.contracts.contract_tests.icd1 import Icd1Suite
from services.contracts.fakes.audit import InMemoryAuditLog
from services.contracts.fakes.registry import InMemoryRegistry
from services.contracts.protocols import AuditLog, Registry


class TestIcd1Registry(Icd1Suite):
    pass


def test_fakes_satisfy_their_protocols():
    assert isinstance(InMemoryRegistry(), Registry)
    assert isinstance(InMemoryAuditLog(), AuditLog)
