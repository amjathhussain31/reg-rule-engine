import pytest
from pydantic import ValidationError

from services.registry.labels import Label, join
from services.registry.models import Clause, GroundingError, Obligation, check_grounding, normalize_ws, span_hash

CLAUSE = Clause(id="CIR-2027-03/4.2(b)", circular_id="CIR-2027-03", path=["4", "4.2", "(b)"],
                text="Reporting entities shall report all cash deposits\n of INR 1,000,000 or more\n"
                     "made by a customer in a day within 15 days.")
SPAN = "shall report all cash deposits of INR 1,000,000 or more"


def ob(**kw):
    base = dict(id="OBL-0142", clause_id=CLAUSE.id, modality="MUST", actor="reporting_entity",
                action="report_cash_transactions", span_text=SPAN, span_hash=span_hash(SPAN),
                threshold={"op": ">=", "value": "1000000", "unit": "INR"})
    base.update(kw)
    return Obligation(**base)


def test_grounded_obligation_passes_despite_line_breaks():
    check_grounding(ob(), CLAUSE)


@pytest.mark.parametrize("kw, msg", [
    (dict(span_text="shall report all cash deposits of INR 2,000,000 or more",
          span_hash=span_hash("shall report all cash deposits of INR 2,000,000 or more")), "verbatim"),
    (dict(span_hash=span_hash("something else")), "span_hash"),
    (dict(clause_id="CIR-2027-03/9.9"), "cites"),
    (dict(threshold={"op": ">=", "value": "5000000", "unit": "INR"}), "threshold"),
])
def test_grounding_failures(kw, msg):
    with pytest.raises(GroundingError, match=msg):
        check_grounding(ob(**kw), CLAUSE)


def test_models_reject_unknown_fields_and_bad_ids():
    with pytest.raises(ValidationError):
        ob(unknown=1)
    with pytest.raises(ValidationError):
        ob(id="bad id")
    with pytest.raises(ValidationError):
        ob(deadline_days=-1)


def test_label_join_is_the_maximum():
    assert join([Label.PUBLIC, Label.INTERNAL, Label.PUBLIC]) is Label.INTERNAL
    assert join([Label.PUBLIC]) is Label.PUBLIC
    with pytest.raises(ValueError):
        join([])


def test_normalize_ws():
    assert normalize_ws("a \n\t b") == "a b"
