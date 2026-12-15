"""P9.2 S3: `TemporalPort` is a complete WorkflowPort (start, status, list, check_decide, decide). Tested with a fake
Temporal client: the real server path is exercised by tests/integration/test_workflow.py in CI."""
import pytest
from temporalio.client import WorkflowUpdateFailedError
from temporalio.exceptions import ApplicationError, WorkflowAlreadyStartedError
from temporalio.service import RPCError, RPCStatusCode

from services.api.ports import TemporalPort
from services.contracts import errors

H = "sha256:" + "c" * 64


class Handle:
    def __init__(self, fake, wid):
        self.fake, self.wid = fake, wid

    async def query(self, q):
        if self.wid not in self.fake.state:
            raise RPCError("not found", RPCStatusCode.NOT_FOUND, b"")
        return self.fake.state[self.wid]

    async def execute_update(self, upd, arg):
        if self.fake.reject:
            raise WorkflowUpdateFailedError(ApplicationError(self.fake.reject))
        self.fake.updates.append(arg)
        return "accepted"


class Fake:
    def __init__(self):
        self.state, self.started, self.updates, self.reject = {}, [], [], None

    async def start_workflow(self, run, inp, *, id, task_queue, id_reuse_policy):
        if id in self.state:
            raise WorkflowAlreadyStartedError(id, "CaseWorkflow")
        self.started.append((inp, id, task_queue))
        self.state[id] = {"stage": "Received", "rule_hash": None}

    def get_workflow_handle(self, wid):
        return Handle(self, wid)

    async def list_workflows(self, query, limit=None):
        for wid in list(self.state):
            yield type("W", (), {"id": wid})()


@pytest.fixture
def port():
    f = Fake()
    p = TemporalPort(f, timeout_s=5)
    yield p, f
    p.close()


def test_start_status_list_and_duplicate(port):
    p, f = port
    p.start("c1", "CIR-1", "maker", "rbi/x.pdf")
    inp, wid, queue = f.started[0]
    assert (inp.case_id, inp.requested_by, wid, queue) == ("c1", "maker", "case-c1", "case-orchestration")
    with pytest.raises(errors.Conflict):
        p.start("c1", "CIR-1", "maker", "rbi/x.pdf")
    f.state["case-c1"] = {"stage": "PendingApproval", "rule_hash": H, "circular_id": "CIR-1", "requested_by": "maker",
                          "risk_tier": "low", "rule": {"rule_id": "R-1", "version": 1, "rule_hash": H}}
    assert p.status("c1")["rule"]["rule_hash"] == H
    assert p.list() == [{"case_id": "c1", "stage": "PendingApproval", "circular_id": "CIR-1", "risk_tier": "low",
                         "requested_by": "maker"}]
    with pytest.raises(errors.NotFound):
        p.status("nope")


def test_check_decide_enforces_stage_requester_and_hash_before_any_update(port):
    p, f = port
    f.state["case-c1"] = {"stage": "Authored", "rule_hash": H, "requested_by": "Maker "}
    with pytest.raises(errors.Conflict):
        p.check_decide("c1", "checker", H)
    f.state["case-c1"]["stage"] = "PendingApproval"
    with pytest.raises(errors.PolicyViolation):
        p.check_decide("c1", "maker", H)                      # normalised comparison: case and spaces
    with pytest.raises(errors.Conflict):
        p.check_decide("c1", "checker", "sha256:" + "d" * 64)
    p.check_decide("c1", "checker", H)
    assert f.updates == []


def test_decide_sends_the_update_and_maps_workflow_refusals_to_contract_errors(port):
    p, f = port
    f.state["case-c1"] = {"stage": "PendingApproval", "rule_hash": H}
    assert p.decide("c1", "checker", "approve", H, "ok") == "accepted"
    assert (f.updates[0].approver, f.updates[0].decision, f.updates[0].rule_hash) == ("checker", "approve", H)
    f.reject = "maker-checker: the requester cannot decide their own case"
    with pytest.raises(errors.PolicyViolation):
        p.decide("c1", "maker", "approve", H, "")
    f.reject = "a decision has already been recorded"
    with pytest.raises(errors.Conflict):
        p.decide("c1", "checker", "approve", H, "")


def test_status_exposes_the_circular_status_the_workflow_keeps_as_circular_status(port):
    """Found by the first Docker demo: the API showed `status: None` under Temporal (InlinePort said live)."""
    p, f = port
    f.state["case-c9"] = {"stage": "NoRuleDrafted", "rule_hash": None, "circular_status": "subsumed"}
    assert p.status("c9")["status"] == "subsumed"
    assert p.status("c9")["circular_status"] == "subsumed"
