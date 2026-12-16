"""Item 5 (2026-12-16): `make clean-workflows` terminates test/demo leftovers and nothing else."""
import pytest

from tools.clean_workflows import decide


@pytest.mark.parametrize("wid", ["rollout-wc-1215105744", "case-wa-1215104727", "rollback-wa-1215103031",
                                 "rollout-emandate-s2", "case-emandate-r9", "case-upilite-1",
                                 "case-emandate-real-6", "rollout-demo-1", "case-test-7"])
def test_test_and_demo_ids_are_cleaned(wid):
    assert decide(wid, "CaseWorkflow", None)[0] is True


@pytest.mark.parametrize("wid", ["case-case-1", "rollout-case-1", "rollback-case-1", "case-emandate-2026-prod",
                                 "case-acme-credit", "rollout-w-1"])
def test_a_case_the_owner_submitted_is_never_touched(wid):
    ok, why = decide(wid, "CaseWorkflow", None)
    assert ok is False and "left alone" in why


def test_a_rollout_is_ended_only_when_it_waits_for_a_human():
    for state in ("halted", "rolled_back", "abandoned", "failed"):
        assert decide("rollout-wc-1", "RolloutWorkflow", state)[0] is True
    for state in ("running", None):
        ok, why = decide("rollout-wc-1", "RolloutWorkflow", state)
        assert ok is False and "left alone" in why
