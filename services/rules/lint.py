"""Rule linter (P2.1): finds rules that are valid but wrong. Spec 4 step 6 and WP3.

Four checks, all deliberately SOUND BUT INCOMPLETE: a finding is always true, but some real problems are not found.
  - unreachable:  the rule can never fire (contradicting conditions, or a condition outside its own scope).
  - overlap:      two rules of the same queue can both fire on one transaction.
  - shadowing:    another rule of the same queue already fires on everything this rule fires on.
  - window:       an aggregate window so long that the state it keeps is large.

How soundness is kept. A condition is read as a conjunction of simple tests on one field against literals
(`x > 5`, `x in [...]`, `x between a and b`, `x == 'a'`). Anything else (`||`, `!`, arithmetic, functions) is
IGNORED and the region is marked inexact. Ignoring a test only makes a region larger, so:
  - "unreachable" may be claimed from an inexact region (the real set is even smaller);
  - "overlap" and "shadowing" are claimed only when every rule involved is exact and has no aggregate (an aggregate
    sums only the rows that match `when`, so two different conditions give different sums). Rules with an
    aggregate are compared only when their whole condition is identical (DUPLICATE_RULE).
Two-valued logic (spec 6.5): a test on NULL is false, so a positive test never matches NULL and `!` is never used
here, because `!(x > 5)` is true for NULL and flipping it would be unsound.
Numbers are real numbers, except that fields with a known scale (`_SCALE`: whole days, two-decimal amounts) are
checked for a gap no representable value can fill, so no OVERLAP is claimed there. For fields without a known scale a
gap smaller than the data's precision is not reported as unreachable (no false alarm).
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal

from services.contracts.models import Diagnostic

from .dsl import ast as A
from .dsl.canonical import canonical_dict
from .dsl.schema import CompiledRule

LONG_WINDOW_DAYS = 30  # [A] windows from this length up are flagged; the schema already caps windows at 90 days
_SEVERITY = {"low": 0, "medium": 1, "high": 2}
_INACTIVE = ("retired", "rejected")

# lint codes
UNREACHABLE_CONDITION = "UNREACHABLE_CONDITION"
UNREACHABLE_AGGREGATE = "UNREACHABLE_AGGREGATE"
ALWAYS_TRUE_CONDITION = "ALWAYS_TRUE_CONDITION"
ALWAYS_TRUE_AGGREGATE = "ALWAYS_TRUE_AGGREGATE"
UNBOUNDED_WINDOW = "UNBOUNDED_WINDOW"
SHADOWED = "SHADOWED"
OVERLAP = "OVERLAP"
DUPLICATE_RULE = "DUPLICATE_RULE"


# ---- the set of values one field may take --------------------------------------------------------------------
@dataclass
class Dom:
    """Values of one field that satisfy a conjunction of tests: an interval (numbers), allowed set, excluded points."""

    lo: Decimal | None = None
    lo_inc: bool = True
    hi: Decimal | None = None
    hi_inc: bool = True
    eq: frozenset | None = None  # None = no restriction
    ne: frozenset = frozenset()

    def copy(self) -> Dom:
        return Dom(self.lo, self.lo_inc, self.hi, self.hi_inc, self.eq, self.ne)

    # -- building
    def add_lo(self, v: Decimal, inc: bool) -> None:
        if self.lo is None or v > self.lo or (v == self.lo and not inc):
            self.lo, self.lo_inc = v, inc

    def add_hi(self, v: Decimal, inc: bool) -> None:
        if self.hi is None or v < self.hi or (v == self.hi and not inc):
            self.hi, self.hi_inc = v, inc

    def add_eq(self, values) -> None:
        values = frozenset(values)
        self.eq = values if self.eq is None else self.eq & values

    def add_cmp(self, op: str, v) -> None:
        if op == "==":
            self.add_eq([v])
        elif op == "!=":
            self.ne = self.ne | {v}
        elif op == ">":
            self.add_lo(v, False)
        elif op == ">=":
            self.add_lo(v, True)
        elif op == "<":
            self.add_hi(v, False)
        elif op == "<=":
            self.add_hi(v, True)

    def merge(self, other: Dom) -> Dom:
        out = self.copy()
        if other.lo is not None:
            out.add_lo(other.lo, other.lo_inc)
        if other.hi is not None:
            out.add_hi(other.hi, other.hi_inc)
        if other.eq is not None:
            out.add_eq(other.eq)
        out.ne = out.ne | other.ne
        return out

    # -- questions
    def contains(self, v) -> bool:
        if self.lo is not None and (v < self.lo or (v == self.lo and not self.lo_inc)):
            return False
        if self.hi is not None and (v > self.hi or (v == self.hi and not self.hi_inc)):
            return False
        return (self.eq is None or v in self.eq) and v not in self.ne

    def _interval_empty(self) -> bool:
        if self.lo is None or self.hi is None:
            return False
        return self.lo > self.hi or (self.lo == self.hi and not (self.lo_inc and self.hi_inc))

    def members(self) -> list | None:
        """The exact values when they are finitely many, else None (an open range or 'anything but ...')."""
        if self._interval_empty():
            return []
        if self.eq is not None:
            return [v for v in self.eq if self.contains(v)]
        if self.lo is not None and self.lo == self.hi:  # a single point
            return [self.lo] if self.contains(self.lo) else []
        return None

    def empty(self) -> bool:
        m = self.members()
        return m is not None and not m

    def subset_of(self, other: Dom) -> bool:
        """Every value allowed here is allowed by `other` (sound: False when unsure)."""
        m = self.members()
        if m is not None:
            return all(other.contains(v) for v in m)
        if other.eq is not None:  # an open set cannot sit inside a finite one
            return False
        if other.lo is not None:
            if self.lo is None or self.lo < other.lo:
                return False
            if self.lo == other.lo and self.lo_inc and not other.lo_inc:
                return False
        if other.hi is not None:
            if self.hi is None or self.hi > other.hi:
                return False
            if self.hi == other.hi and self.hi_inc and not other.hi_inc:
                return False
        # every point `other` excludes must already be excluded here
        return all(p in self.ne or not self._in_interval(p) for p in other.ne)

    def _in_interval(self, v) -> bool:
        if self.lo is not None and (v < self.lo or (v == self.lo and not self.lo_inc)):
            return False
        return not (self.hi is not None and (v > self.hi or (v == self.hi and not self.hi_inc)))


@dataclass
class Region:
    """Where a rule can fire, as one Dom per field (plus 'dead' if it provably cannot)."""

    doms: dict[str, Dom] = field(default_factory=dict)
    exact: bool = True  # False once any part of the condition was ignored
    dead: str | None = None  # why it can never fire

    def constrain(self, name: str, apply) -> None:
        d = self.doms.setdefault(name, Dom())
        apply(d)
        if d.empty() and self.dead is None:
            self.dead = f"no value of {name} satisfies all the tests on it"


def _flip(op: str) -> str:
    return {"<": ">", "<=": ">=", ">": "<", ">=": "<="}.get(op, op)


def _lit_cmp(op: str, a, b) -> bool | None:
    try:
        return {"==": a == b, "!=": a != b, "<": a < b, "<=": a <= b, ">": a > b, ">=": a >= b}[op]
    except TypeError:
        return None


def _add_node(region: Region, node) -> None:
    """Read one conjunct into the region; ignore (and mark inexact) what is not a simple test."""
    if isinstance(node, A.And):
        for item in node.items:
            _add_node(region, item)
    elif isinstance(node, A.Lit) and node.type is A.T.BOOL:
        if not node.value and region.dead is None:
            region.dead = "the condition contains the constant false"
    elif isinstance(node, A.Not) and isinstance(node.x, A.Lit) and node.x.type is A.T.BOOL:
        _add_node(region, A.Lit(not node.x.value, A.T.BOOL))
    elif isinstance(node, A.Cmp):
        left, right, op = node.left, node.right, node.op
        if isinstance(left, A.Lit) and isinstance(right, A.Field):
            left, right, op = right, left, _flip(op)
        if isinstance(left, A.Field) and isinstance(right, A.Lit):
            region.constrain(left.name, lambda d, op=op, v=right.value: d.add_cmp(op, v))
        elif isinstance(left, A.Lit) and isinstance(right, A.Lit):
            res = _lit_cmp(op, left.value, right.value)
            if res is False and region.dead is None:
                region.dead = "the condition compares two constants and it is false"
            elif res is None:
                region.exact = False
        else:
            region.exact = False
    elif isinstance(node, A.In) and isinstance(node.x, A.Field) and all(isinstance(i, A.Lit) for i in node.items):
        region.constrain(node.x.name, lambda d, vals=[i.value for i in node.items]: d.add_eq(vals))
    elif (isinstance(node, A.Between) and isinstance(node.x, A.Field)
          and isinstance(node.lo, A.Lit) and isinstance(node.hi, A.Lit)):
        def apply(d, lo=node.lo.value, hi=node.hi.value):
            d.add_lo(lo, True)
            d.add_hi(hi, True)
        region.constrain(node.x.name, apply)
    elif isinstance(node, A.Or):
        branches = []
        for item in node.items:
            sub = Region()
            _add_node(sub, item)
            branches.append(sub)
        if all(b.dead for b in branches) and region.dead is None:
            region.dead = "every alternative of an 'or' is impossible"
        region.exact = False
    else:
        region.exact = False


def region_of(c: CompiledRule) -> Region:
    """Where this rule can fire, from its scope and its `when` (the aggregate is not part of the region)."""
    region = Region()
    sc = c.rule.scope
    if sc.segments:
        region.constrain("customer.segment", lambda d: d.add_eq(sc.segments))
    if sc.channels:
        region.constrain("txn.channel", lambda d: d.add_eq(sc.channels))
    if sc.currency:
        region.constrain("txn.currency", lambda d: d.add_eq([sc.currency]))
    _add_node(region, c.when_ast)
    return region


_SCALE = {"account.age_days": 0, "txn.amount": 2}  # digits after the point the data contract allows (spec 5.1, 6.7)


def _no_representable_value(name: str, d: Dom) -> bool:
    """True when no value the field can take satisfies the domain (e.g. age_days > 5 and age_days < 6,
    amount == 5.001, or every grid value of an interval excluded by `!=`)."""
    scale = _SCALE.get(name)
    if scale is None:
        return False
    step = Decimal(1).scaleb(-scale)
    m = d.members()
    if m is not None:  # a finite set: is any member on the field's grid?
        return not any(Decimal(v) == Decimal(v).quantize(step) for v in m)
    if d.lo is None or d.hi is None:
        return False
    first = (d.lo / step).to_integral_value(rounding=ROUND_CEILING) * step
    if first == d.lo and not d.lo_inc:
        first += step
    last = (d.hi / step).to_integral_value(rounding=ROUND_FLOOR) * step
    if last == d.hi and not d.hi_inc:
        last -= step
    if first > last:
        return True
    n = int((last - first) / step) + 1
    return n <= len(d.ne) and all(first + k * step in d.ne for k in range(n))


def intersect(a: Region, b: Region) -> Region:
    out = Region(exact=a.exact and b.exact)
    for name in {*a.doms, *b.doms}:
        da, db = a.doms.get(name), b.doms.get(name)
        out.doms[name] = da.copy() if db is None else db.copy() if da is None else da.merge(db)
        if (out.doms[name].empty() or _no_representable_value(name, out.doms[name])) and out.dead is None:
            out.dead = f"no value of {name} satisfies both"
    return out


def region_subset(a: Region, b: Region) -> bool:
    """Everything A can match is matched by B. Needs B exact: an ignored test of B could still exclude a row."""
    if not b.exact:
        return False
    if a.dead:
        return True
    if b.dead:  # a rule that can fire is never inside one that cannot
        return False
    for name, db in b.doms.items():
        da = a.doms.get(name)
        if da is None or not da.subset_of(db):
            return False
    return True


# ---- effective periods ----------------------------------------------------------------------------------------
def _period_overlaps(a, b) -> bool:
    a_ends_before = a.to is not None and a.to <= b.from_
    b_ends_before = b.to is not None and b.to <= a.from_
    return not (a_ends_before or b_ends_before)


def _period_within(a, b) -> bool:
    if a.from_ < b.from_:
        return False
    return b.to is None or (a.to is not None and a.to <= b.to)


def _diag(code: str, severity: str, message: str, path: str | None = None) -> Diagnostic:
    return Diagnostic(code=code, severity=severity, message=message, path=path)


# ---- checks on one rule ---------------------------------------------------------------------------------------
def lint_rule(c: CompiledRule) -> list[Diagnostic]:
    out: list[Diagnostic] = []
    region = region_of(c)
    if region.dead:
        out.append(_diag(UNREACHABLE_CONDITION, "error",
                         f"this rule can never fire: {region.dead} (scope and 'when' are checked together)", "/when"))
    elif region.exact and not region.doms:  # scope restrictions are part of region.doms
        out.append(_diag(ALWAYS_TRUE_CONDITION, "warning",
                         "the 'when' condition is always true and the scope is not restricted: the rule looks at "
                         "every transaction", "/when"))
    agg = c.rule.aggregate
    if agg is not None:
        if agg.fn in ("count", "count_distinct") and c.agg_value is not None:
            if agg.op == "<" and c.agg_value == 0:
                out.append(_diag(UNREACHABLE_AGGREGATE, "error",
                                 "a count is never below 0, so this rule can never fire", "/aggregate"))
            elif agg.op == ">=" and c.agg_value == 0:
                out.append(_diag(ALWAYS_TRUE_AGGREGATE, "warning",
                                 "a count is always at least 0, so the aggregate test never filters anything",
                                 "/aggregate"))
        if c.window is not None and c.window.days >= LONG_WINDOW_DAYS:
            out.append(_diag(UNBOUNDED_WINDOW, "warning",
                             f"window of {agg.over} keeps a long history per group (flagged from "
                             f"{LONG_WINDOW_DAYS} days); check that the state size is acceptable", "/aggregate/over"))
    return out


# ---- checks against other rules ---------------------------------------------------------------------------------
def _same_condition(a: CompiledRule, b: CompiledRule) -> bool:
    """Identical scope, `when`, aggregate and queue (status, version, rationale, provenance and period aside)."""
    def key(c: CompiledRule) -> str:
        d = canonical_dict(c)  # normalised: sorted scope and group_by, canonical when and threshold text
        for k in ("id", "version", "status", "rationale", "provenance", "effective", "action"):
            d.pop(k, None)
        d["queue"] = c.rule.action.queue
        return json.dumps(d, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return key(a) == key(b)


def lint_against(c: CompiledRule, others: list[CompiledRule]) -> list[Diagnostic]:
    """Findings between this rule and the other rules in the registry (same rule id = older versions: skipped)."""
    out: list[Diagnostic] = []
    mine = c.rule
    ra = region_of(c)
    for o in sorted(others, key=lambda x: (x.rule.id, x.rule.version)):
        theirs = o.rule
        if theirs.id == mine.id or theirs.status in _INACTIVE or theirs.action.queue != mine.action.queue:
            continue
        if not _period_overlaps(mine.effective, theirs.effective):
            continue
        label = f"{theirs.id} v{theirs.version}"
        if mine.aggregate is not None or theirs.aggregate is not None:
            if mine.aggregate and theirs.aggregate and _same_condition(c, o):
                out.append(_diag(DUPLICATE_RULE, "warning",
                                 f"same condition, aggregate and queue as {label}: both raise the same alert", None))
            continue  # aggregates sum only matching rows, so different conditions cannot be compared safely
        rb = region_of(o)
        if not (ra.exact and rb.exact) or ra.dead or rb.dead:
            continue
        if region_subset(ra, rb) and _period_within(mine.effective, theirs.effective):
            if _SEVERITY[theirs.action.severity] >= _SEVERITY[mine.action.severity]:
                out.append(_diag(SHADOWED, "warning",
                                 f"{label} already raises this queue's alert on every transaction this rule would "
                                 f"(same or higher severity): this rule adds nothing", None))
                continue
        if not intersect(ra, rb).dead:
            out.append(_diag(OVERLAP, "warning",
                             f"can fire together with {label} on the same queue: one transaction may raise two alerts",
                             None))
    return out

