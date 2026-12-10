"""Rule diff and conflict analysis (P2.2).

`diff_rules` says WHAT changed (field paths, from the canonical form, so cosmetic edits show nothing) and, in plain
words, what the change does to the set of rows the rule looks at, its threshold and its period. The direction of a
change in the rows (wider, narrower, same) is claimed only when the lint region logic can prove it; otherwise the
summary says it cannot compare automatically. `find_conflicts` lists POTENTIAL conflicts with other rules: they are
prompts for a human reviewer, not proofs.
"""
from __future__ import annotations

from .dsl.ast import fmt_decimal
from .dsl.canonical import canonical_dict
from .dsl.schema import CompiledRule
from .lint import _INACTIVE, _period_overlaps, _period_within, intersect, region_of, region_subset

_AGG_SHAPE = ("fn", "field", "over", "group_by")


def _flatten(d, prefix=""):
    if isinstance(d, dict):
        for k, v in d.items():
            yield from _flatten(v, f"{prefix}.{k}" if prefix else k)
    else:
        yield prefix, d


def changed_fields(a: CompiledRule, b: CompiledRule) -> list[str]:
    """Paths (dotted) of the hash-relevant fields that differ, sorted. Lifecycle fields (version, status) are not
    part of the rule's meaning and are left out; a field present on one side only counts as changed."""
    skip = {"version", "status"}
    fa = {k: v for k, v in _flatten(canonical_dict(a)) if k.split(".")[0] not in skip}
    fb = {k: v for k, v in _flatten(canonical_dict(b)) if k.split(".")[0] not in skip}
    # an aggregate or scope object that appears or disappears is reported as that object, not as each leaf
    paths = {k for k in fa.keys() | fb.keys() if fa.get(k, _MISSING) != fb.get(k, _MISSING)}
    return sorted(paths)


_MISSING = object()


def _rows_sentence(a: CompiledRule, b: CompiledRule) -> str | None:
    ra, rb = region_of(a), region_of(b)
    if not (ra.exact and rb.exact):
        return ("the rows it looks at changed in a way that cannot be compared automatically "
                "(the condition uses 'or', 'not' or arithmetic)")
    ab, ba = region_subset(ra, rb), region_subset(rb, ra)
    if ab and ba:
        return None  # same rows: nothing to say (the text may still differ, e.g. a reordered condition)
    ea, eb = a.rule.effective, b.rule.effective
    # `region_of` covers scope and `when` only; the effective period also decides which rows fire, so a direction
    # is claimed only where the period moves the same way (or did not move)
    if ab and _period_within(ea, eb):
        return "it now looks at MORE rows or an unchanged set: everything the old rule looked at, possibly more"
    if ba and _period_within(eb, ea):
        return "it now looks at FEWER rows or an unchanged set: at most what the old rule looked at"
    if ab or ba:
        return ("the rows it looks at and the effective period changed together: "
                "the rows cannot be compared automatically")
    return "it now looks at a DIFFERENT set of rows: neither contains the other"


def _threshold_sentence(a: CompiledRule, b: CompiledRule, rows_changed: bool) -> str | None:
    x, y = a.rule.aggregate, b.rule.aggregate
    va = fmt_decimal(a.agg_value) if a.agg_value is not None else None
    vb = fmt_decimal(b.agg_value) if b.agg_value is not None else None
    if x is None and y is None:
        return None
    if rows_changed:
        # `when` also decides which rows are summed (spec 6.5 item 4), so a threshold direction would be a guess
        return ("the aggregate test changed together with the condition, scope or period: the alert volume cannot be "
                "compared automatically")
    if x is None:
        return ("an aggregate test was ADDED: the rule now needs the aggregate to hold as well, "
                "so it fires on the same rows or fewer")
    if y is None:
        return ("the aggregate test was REMOVED: the rule now fires on every matching row, "
                "so it fires on the same rows or more")
    if any(getattr(x, k) != getattr(y, k) for k in _AGG_SHAPE):
        return ("the aggregate itself changed (function, field, window or grouping): "
                "alert volume cannot be compared automatically")
    if x.op == y.op and a.agg_value != b.agg_value:
        if x.op in (">", ">="):
            more = b.agg_value < a.agg_value
        elif x.op in ("<", "<="):
            more = b.agg_value > a.agg_value
        else:
            return f"the aggregate threshold changed from {va} to {vb}"
        return (f"the aggregate threshold moved from {va} to {vb}: "
                f"the same number or {'MORE' if more else 'FEWER'} alerts on the same data")
    if x.op != y.op or a.agg_value != b.agg_value:
        return f"the aggregate test changed from '{x.op} {va}' to '{y.op} {vb}'"
    return None


def semantic_summary(a: CompiledRule, b: CompiledRule) -> str:
    fields = changed_fields(a, b)
    if not fields:
        return "No change in meaning: the two versions have the same content hash." + (
            " Only lifecycle fields (version, status) differ." if (a.rule.version, a.rule.status) != (
                b.rule.version, b.rule.status) else "")
    parts = []
    rows = _rows_sentence(a, b) if any(f.startswith(("when", "scope")) for f in fields) else None
    if rows:
        parts.append(rows[0].upper() + rows[1:])
    # the effective period also decides which rows fire (evaluate._in_effect), so it blocks a direction claim too
    rows_changed = any(f.startswith(("when", "scope", "effective")) for f in fields)
    thr = _threshold_sentence(a, b, rows_changed) if any(f.startswith("aggregate") for f in fields) else None
    if thr:
        parts.append(thr[0].upper() + thr[1:])
    if any(f.startswith("effective") for f in fields):
        ea, eb = a.rule.effective, b.rule.effective
        parts.append(f"The effective period changed from {ea.from_}..{ea.to or 'open'} "
                     f"to {eb.from_}..{eb.to or 'open'}")
    if any(f.startswith("action") for f in fields):
        xa, xb = a.rule.action, b.rule.action
        parts.append(f"The alert changed from queue {xa.queue} / {xa.severity} to queue {xb.queue} / {xb.severity}")
    if any(f.startswith(("rationale", "provenance")) for f in fields):
        parts.append("The rationale or provenance text changed (it is part of the content hash, so this is a new hash)")
    if not parts:
        parts.append("The condition text changed but it looks at the same rows")
    return ". ".join(parts) + "."


def _same_text(a: CompiledRule, b: CompiledRule) -> bool:
    da, db = canonical_dict(a), canonical_dict(b)
    for d in (da, db):
        for k in ("id", "version", "status", "rationale", "provenance", "effective", "action", "aggregate"):
            d.pop(k, None)
    return da == db


def find_conflicts(c: CompiledRule, others: list[CompiledRule]) -> list[str]:
    """Potential conflicts of `c` with the other rules (older versions of the same id and retired rules are skipped)."""
    out: list[str] = []
    me = c.rule
    ra = region_of(c)
    for o in sorted(others, key=lambda x: (x.rule.id, x.rule.version)):
        t = o.rule
        if t.id == me.id or t.status in _INACTIVE or not _period_overlaps(me.effective, t.effective):
            continue
        label = f"{t.id} v{t.version}"
        same_queue = t.action.queue == me.action.queue
        if (same_queue and me.aggregate and t.aggregate and _same_text(c, o)
                and all(getattr(me.aggregate, k) == getattr(t.aggregate, k) for k in _AGG_SHAPE)
                and (me.aggregate.op, c.agg_value) != (t.aggregate.op, o.agg_value)):
            out.append(f"DIFFERENT_THRESHOLD: {label} watches the same rows and aggregate on queue {me.action.queue} "
                       f"with a different test ('{t.aggregate.op} {fmt_decimal(o.agg_value)}' against "
                       f"'{me.aggregate.op} {fmt_decimal(c.agg_value)}')")
            continue
        if same_queue and not me.aggregate and not t.aggregate:
            rb = region_of(o)
            if ra.exact and rb.exact and not ra.dead and not rb.dead and not intersect(ra, rb).dead \
                    and t.action.severity != me.action.severity:
                out.append(f"SEVERITY_MISMATCH: {label} can fire on the same transaction on queue {me.action.queue} "
                           f"with severity {t.action.severity}, this rule uses {me.action.severity}")
                continue
        if t.provenance.obligation == me.provenance.obligation and not _same_text(c, o):
            out.append(f"SAME_OBLIGATION: {label} implements obligation {me.provenance.obligation} with a different "
                       f"condition; one of the two may be stale")
    return out
