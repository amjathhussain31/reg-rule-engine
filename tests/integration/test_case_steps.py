"""P6.1: the case steps on real components (registry, audit, ingestion, agents, compiler, backtester), IDs only."""
from datetime import date
from pathlib import Path

import pytest

from data.generator import generate
from services.agents.applicability import BankProfile
from services.contracts.fakes.audit import InMemoryAuditLog
from services.contracts.fakes.registry import InMemoryRegistry
from services.contracts.models import RuleRef
from services.rules.backtest import Backtester
from services.rules.snapshot import ParquetSnapshotStore
from services.rules.snapshot_registration import create_and_pin
from services.workflow.case_steps import CaseDeps, CaseSteps, DocumentStore
from tests.agents_helpers import GOOD_8A_RULE, TaskClient, emandate_extraction

ROOT = Path(__file__).resolve().parents[2]
BANK = BankProfile(id="BANK", licence="scheduled_commercial_bank", products=["cards", "upi", "ppi"],
                   roles=["issuer", "acquirer", "payment_system_participant"])


@pytest.fixture
def steps(tmp_path):
    reg, audit = InMemoryRegistry(), InMemoryAuditLog()
    store = ParquetSnapshotStore(tmp_path / "snap")
    create_and_pin(store, reg, "snapshot:syn-1", generate(3000, seed=4), actor="registrar", audit=audit,
                   synthetic=True, masking="none")
    author = TaskClient({"extraction": emandate_extraction, "policy_mapping": {"verdict": "GAP", "cited": []},
                         "rule_authoring": GOOD_8A_RULE})
    critic = TaskClient({"extraction_critic": {"findings": []}}, model="cloud-fast")
    deps = CaseDeps(registry=reg, audit=audit, documents=DocumentStore(ROOT / "samples"), author=author,
                    critic=critic, profile=BANK, backtester=Backtester(store, registry=reg),
                    snapshot_id="snapshot:syn-1", effective_from=date(2026, 4, 21))
    return CaseSteps(deps), reg, audit, author, critic


def test_live_circular_runs_from_intake_to_backtest_with_ids_only_and_full_audit(steps):
    s, reg, audit, author, critic = steps
    ing = s.ingest("case-1", "maker", "rbi/emandate-framework-2026.pdf", "RBI-EMANDATE-2026")
    assert ing["status"] == "live" and ing["draftable"] and ing["clause_count"] > 30
    app = s.check_applicability("case-1", "RBI-EMANDATE-2026", ing["status"], ing["parent_ref"])
    assert app["verdict"] == "applies" and app["decided_by"] == "rules"
    ex = s.extract_obligations("case-1", "RBI-EMANDATE-2026")
    assert len(ex["obligation_ids"]) == 14
    assert critic.calls and critic.calls[0]["exclude"] == ["openai-gpt-oss"]      # critic: the other family
    maps = s.map_policies("case-1", ex["obligation_ids"])
    assert len(maps) == 14
    ref = s.author_rule("case-1", maps, ing["draftable"])
    assert ref is not None
    rule = reg.get_rule_version(RuleRef(**ref))
    assert rule["status"] == "draft" and rule["provenance"]["circular"] == "RBI-EMANDATE-2026"
    assert s.validate_rule("case-1", ref)["ok"]
    bt = s.run_backtest("case-1", ref)
    report = reg.get_impact_report(bt["impact_id"])
    assert report.rule_hash == ref["rule_hash"] and report.fires > 0
    pk = s.build_evidence_pack("case-1", ref, bt["impact_id"], ex["critic"], ex["clarifications"])
    pack = reg.get_approval_pack(pk["pack_id"])
    assert pack.rule.rule_hash == ref["rule_hash"] and pack.impact_summary["result_hash"] == bt["result_hash"]
    assert pk == s.build_evidence_pack("case-1", ref, bt["impact_id"], ex["critic"], ex["clarifications"])  # same id
    lin = reg.lineage(RuleRef(**ref))
    assert lin.obligations and lin.clauses and bt["impact_id"] in lin.impacts       # invariant 3 so far
    actions = [e.action for e in audit.events]
    for a in ("stage.snapshot_pinned", "case.received", "stage.applicability", "obligations.extracted",
              "mapping.created", "rule.drafted", "rule.validated", "backtest.completed", "pack.built"):
        assert a in actions
    assert audit.verify().ok
    for call in author.calls:                       # agents name labelled artefacts, never send raw data
        assert all(a.startswith(("circular:", "obligation:", "mapping:", "policy:", "rule:"))
                   for a in call["artifacts"])


def test_subsumed_circular_drafts_no_rule(steps):
    s, reg, *_ = steps
    ing = s.ingest("case-2", "maker", "rbi/upi-lite-offline-amendment-2024.pdf", "RBI-UPILITE-2024")
    assert ing["status"] == "subsumed" and not ing["draftable"]
    app = s.check_applicability("case-2", "RBI-UPILITE-2024", ing["status"], ing["parent_ref"])
    assert app["verdict"] == "not_applies" and app["parent_ref"].endswith("S1264/02-14-003/2021-2022")
    assert s.author_rule("case-2", [], ing["draftable"]) is None


def test_document_store_refuses_paths_outside_its_root(steps):
    s, *_ = steps
    from services.contracts import errors
    for bad in ("../CLAUDE.md", "/etc/passwd", "rbi/../../CLAUDE.md", "rbi/missing.pdf"):
        with pytest.raises((errors.SchemaFailure, errors.NotFound)):
            s.d.documents.get(bad)


def _mapped(steps):
    s, reg, *_ = steps
    s.ingest("case-1", "maker", "rbi/emandate-framework-2026.pdf", "RBI-EMANDATE-2026")
    ex = s.extract_obligations("case-1", "RBI-EMANDATE-2026")
    return s, reg, s.map_policies("case-1", ex["obligation_ids"])


def test_mapping_without_any_policy_corpus_is_public_so_a_public_only_model_can_author_the_rule(steps):
    """Found by the first real-model run: every mapping was INTERNAL, so the gateway refused the rule author."""
    from services.registry.labels import Label
    s, reg, maps = _mapped(steps)
    assert maps and all(reg.label_of(m) == Label.PUBLIC for m in maps)


def test_mapping_stays_internal_as_soon_as_a_policy_corpus_exists(steps):
    from services.registry.labels import Label
    s, reg, *_ = steps
    s.d.index_texts["policy:POL-1/1"] = "bank policy text"      # the mapper may now have been shown bank text
    s, reg, maps = _mapped(steps)
    assert maps and all(reg.label_of(m) == Label.INTERNAL for m in maps)


def test_an_unsupported_first_candidate_does_not_end_the_case_the_next_one_is_tried(steps):
    """Found by the first real-model run: the model rightly said 'unsupported' for a notification duty and the case
    ended with no rule, although a later obligation (the AFA limit) was expressible."""
    s, reg, audit, author, critic = steps
    answers = iter([{"unsupported": "the DSL has no notification field"}])
    author.answers["rule_authoring"] = lambda msgs: next(answers, GOOD_8A_RULE)
    ing = s.ingest("case-1", "maker", "rbi/emandate-framework-2026.pdf", "RBI-EMANDATE-2026")
    ex = s.extract_obligations("case-1", "RBI-EMANDATE-2026")
    ref = s.author_rule("case-1", s.map_policies("case-1", ex["obligation_ids"]), ing["draftable"])
    assert ref is not None
    assert len([c for c in author.calls if c["task"] == "rule_authoring"]) >= 2
    failed = [e for e in audit.events if e.action == "stage.authoring_failed"]
    assert len(failed) == 1
