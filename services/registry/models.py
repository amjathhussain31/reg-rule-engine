"""Registry data contracts: Circular, Clause, Obligation, and the deterministic grounding check.

These Pydantic models are the typed hand-off between pipeline steps. JSON Schemas in
`schemas/` are generated from them (tools/export_schemas.py), never edited by hand.
"""
from __future__ import annotations

import hashlib
from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict
from pydantic import Field as PField

from .labels import Label


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


def normalize_ws(text: str) -> str:
    """Collapse whitespace runs so PDF line breaks do not defeat verbatim matching."""
    return " ".join(text.split())


def span_hash(text: str) -> str:
    return "sha256:" + hashlib.sha256(normalize_ws(text).encode("utf-8")).hexdigest()


class Clause(_Strict):
    id: str = PField(min_length=1)  # e.g. CIR-2027-03/4.2(b)
    circular_id: str
    path: list[str]  # heading path, e.g. ["4", "4.2", "(b)"]
    text: str
    page: int | None = None
    refers_to: list[str] = PField(default_factory=list)  # resolved cross-references (clause ids)


class Circular(_Strict):
    id: str = PField(min_length=1)
    source_url: str | None = None
    content_hash: str = PField(pattern=r"^sha256:[0-9a-f]{64}$")
    title: str
    issued: date | None = None
    effective_from: date | None = None
    supersedes: list[str] = PField(default_factory=list)
    label: Label = Label.PUBLIC
    clauses: list[Clause] = PField(default_factory=list)


class Threshold(_Strict):
    op: Literal[">=", ">", "<=", "<", "==", "!="]
    value: str  # decimal string, never a float
    unit: str | None = None  # e.g. INR, days


class Obligation(_Strict):
    id: str = PField(pattern=r"^OBL-[A-Z0-9-]+$")
    clause_id: str
    modality: Literal["MUST", "MUST_NOT", "SHOULD", "MAY"]
    actor: str
    action: str
    condition: dict = PField(default_factory=dict)
    threshold: Threshold | None = None
    deadline_days: int | None = PField(default=None, ge=0)
    effective_from: date | None = None
    span_text: str = PField(min_length=1)  # verbatim from the clause
    span_hash: str = PField(pattern=r"^sha256:[0-9a-f]{64}$")
    automatable: Literal["yes", "partial", "no", "unknown"] = "unknown"
    label: Label = Label.PUBLIC
    extraction: dict = PField(default_factory=dict)  # model id, prompt version, critic verdict, ...


class GroundingError(ValueError):
    pass


def check_grounding(ob: Obligation, clause: Clause) -> None:
    """Deterministic anti-hallucination check. Raises GroundingError unless:
    the obligation points at this clause, its span_text appears verbatim (modulo whitespace)
    in the clause text, and its span_hash matches that text."""
    if ob.clause_id != clause.id:
        raise GroundingError(f"obligation {ob.id} cites {ob.clause_id}, not {clause.id}")
    if normalize_ws(ob.span_text) not in normalize_ws(clause.text):
        raise GroundingError(f"obligation {ob.id}: span is not a verbatim substring of clause {clause.id}")
    if ob.span_hash != span_hash(ob.span_text):
        raise GroundingError(f"obligation {ob.id}: span_hash does not match span_text")
    if ob.threshold is not None and ob.threshold.value not in normalize_ws(clause.text).replace(",", ""):
        raise GroundingError(f"obligation {ob.id}: threshold {ob.threshold.value} does not appear in the clause")
