"""P4.3: hidden-text flags, circular status (live / withdrawn / subsumed), cross references and amendments.

Deterministic, no model: the status of a circular decides whether any rule may be drafted from it, so it must not
depend on an LLM. Rules:
- A "Withdrawn" stamp makes the circular WITHDRAWN; a "Subsumed within ... circular <ref> dated <date>" stamp makes it
  SUBSUMED and records the parent reference. Neither may be the sole source of a live rule (`draftable` is False).
- Hidden text (invisible HTML or PDF glyphs) is a FLAG for the reviewer: it is never part of a clause.
- References to other RBI circulars are extracted by their reference number; "Amendment to <title>" in the
  preamble makes the circular an amendment of that title.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import StrEnum

from .parse import ParseResult


class CircularStatus(StrEnum):
    LIVE = "live"
    WITHDRAWN = "withdrawn"
    SUBSUMED = "subsumed"


class Flag(StrEnum):
    HIDDEN_TEXT = "hidden_text"
    WATERMARK = "watermark"
    AMENDMENT = "amendment"


# RBI reference numbers, e.g. CO.DPSS.POLC.No.S1264/02-14-003/2021-2022, DPSS.CO.PD.No.447/02.14.003/2019-20,
# DOR.AML.REC.49/14.01.001/2024-25, RBI/2024-25/93
_REF = re.compile(r"\b(?:[A-Z]{2,6}\.){1,4}(?:[A-Z]{2,6}\.)?(?:No\.?\s?)?S?-?\s?\d{1,5}(?:/\d{1,2})?"
                  r"/\d{2}[.\-]\d{2}[.\-]\d{3}/\d{4}(?:-\d{2,4})?"
                  r"|\bRBI/(?:[A-Z]{2,6}/)?\d{4}-\d{2,4}/\d{1,4}\b")
_DATE = re.compile(r"(January|February|March|April|May|June|July|August|September|October|November|December)"
                   r"\s+\d{1,2},\s+\d{4}")
_AMEND = re.compile(r"Amendment to (?:the )?(?P<t>[^\n]{5,160}?)(?:\s+dated\b|\n|$)")
_PARA = re.compile(r"\b[Pp]aragraph\s+(?P<p>\d{1,3}(?:\([a-z]{1,4}\))*)")


def _flat(t: str) -> str:
    """One line of text. A number split across table cells keeps only its first part (never guessed)."""
    return re.sub(r"\s*\n\s*", " ", t)


def _norm_ref(r: str) -> str:
    return re.sub(r"\s+", "", r)


@dataclass
class Assessment:
    status: CircularStatus
    draftable: bool                                    # may a live rule be drafted from this circular alone?
    flags: list[Flag] = field(default_factory=list)
    parent_ref: str | None = None                      # SUBSUMED: the circular it lives on in
    parent_date: str | None = None
    own_refs: list[str] = field(default_factory=list)  # reference numbers in the preamble (the circular's own)
    references: list[str] = field(default_factory=list)  # other circulars cited in the clauses
    amends: str | None = None
    paragraph_refs: dict[str, list[str]] = field(default_factory=dict)  # clause id -> "paragraph 10(f)" targets
    reasons: list[str] = field(default_factory=list)


def assess(r: ParseResult) -> Assessment:
    marks = " ".join(r.watermarks)
    low = marks.lower()
    flags: list[Flag] = []
    reasons: list[str] = []
    if r.hidden_text:
        flags.append(Flag.HIDDEN_TEXT)
        reasons.append(f"{len(r.hidden_text)} hidden text block(s) excluded from the clauses")
    if r.watermarks:
        flags.append(Flag.WATERMARK)
    status, parent_ref, parent_date = CircularStatus.LIVE, None, None
    if "withdrawn" in low:
        status = CircularStatus.WITHDRAWN
        reasons.append("watermark says Withdrawn")
    elif "subsumed" in low:
        status = CircularStatus.SUBSUMED
        m, d = _REF.search(marks), _DATE.search(marks)
        parent_ref = _norm_ref(m.group(0)) if m else None
        parent_date = d.group(0) if d else None
        reasons.append(f"watermark says subsumed within {parent_ref or 'an unnamed circular'}"
                       + (f" dated {parent_date}" if parent_date else ""))

    pre = next((s.clause.text for s in r.spans if s.clause.path == ["preamble"]), "")
    own = []
    head_end = d.end() if (d := _DATE.search(pre)) else min(len(pre), 300)
    for m in _REF.finditer(pre[:head_end]):  # own reference numbers sit above the issue date
        ref = _norm_ref(m.group(0))
        if ref not in own:
            own.append(ref)
    refs: list[str] = []
    for s in r.spans:
        for m in _REF.finditer(_flat(s.clause.text)):
            ref = _norm_ref(m.group(0))
            if ref not in own and ref not in refs and ref != parent_ref:
                refs.append(ref)
    am = _AMEND.search(pre)
    amends = " ".join(am.group("t").split()) if am else None
    if amends:
        flags.append(Flag.AMENDMENT)
        reasons.append(f"amends: {amends}")
    paras: dict[str, list[str]] = {}
    for s in r.spans:
        found = sorted({m.group("p") for m in _PARA.finditer(s.clause.text)})
        if found:
            paras[s.clause.id] = found
    return Assessment(status=status, draftable=status is CircularStatus.LIVE, flags=flags, parent_ref=parent_ref,
                      parent_date=parent_date, own_refs=own, references=refs, amends=amends, paragraph_refs=paras,
                      reasons=reasons)
