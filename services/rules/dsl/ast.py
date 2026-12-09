"""Abstract syntax tree for DSL v1 expressions, plus a canonical printer.

The printer output is what gets hashed: two expressions that differ only in
whitespace or redundant parentheses print identically.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from .fields import T


class DSLError(Exception):
    """Base class for all DSL errors."""


class ParseError(DSLError):
    pass


class SemanticError(DSLError):
    pass


@dataclass(frozen=True)
class Lit:
    value: object  # Decimal, str or bool
    type: T


@dataclass(frozen=True)
class Field:
    name: str


@dataclass(frozen=True)
class Neg:
    x: object


@dataclass(frozen=True)
class Arith:
    op: str  # + - *
    left: object
    right: object


@dataclass(frozen=True)
class Cmp:
    op: str  # == != < <= > >=
    left: object
    right: object


@dataclass(frozen=True)
class In:
    x: object
    items: tuple


@dataclass(frozen=True)
class Between:
    x: object
    lo: object
    hi: object


@dataclass(frozen=True)
class Not:
    x: object


@dataclass(frozen=True)
class And:
    items: tuple


@dataclass(frozen=True)
class Or:
    items: tuple


@dataclass(frozen=True)
class Call:
    name: str
    args: tuple


def fmt_decimal(d: Decimal) -> str:
    """Canonical decimal text: no exponent, no trailing zeros."""
    s = format(d.normalize(), "f")
    return "0" if s in ("-0", "") else s


def children(node) -> tuple:
    if isinstance(node, (Lit, Field)):
        return ()
    if isinstance(node, (Neg, Not)):
        return (node.x,)
    if isinstance(node, (Arith, Cmp)):
        return (node.left, node.right)
    if isinstance(node, In):
        return (node.x, *node.items)
    if isinstance(node, Between):
        return (node.x, node.lo, node.hi)
    if isinstance(node, (And, Or)):
        return tuple(node.items)
    if isinstance(node, Call):
        return tuple(node.args)
    raise TypeError(f"unknown node {node!r}")


def depth(node) -> int:
    kids = children(node)
    return 1 + (max(depth(k) for k in kids) if kids else 0)


def node_count(node) -> int:
    return 1 + sum(node_count(k) for k in children(node))


def to_canonical(node) -> str:
    """Deterministic, fully parenthesised text for an expression."""
    if isinstance(node, Lit):
        if node.type is T.STR:
            return "'" + node.value + "'"
        if node.type is T.BOOL:
            return "true" if node.value else "false"
        return fmt_decimal(node.value)
    if isinstance(node, Field):
        return node.name
    if isinstance(node, Neg):
        return f"(-{to_canonical(node.x)})"
    if isinstance(node, Not):
        return f"(!{to_canonical(node.x)})"
    if isinstance(node, (Arith, Cmp)):
        return f"({to_canonical(node.left)} {node.op} {to_canonical(node.right)})"
    if isinstance(node, In):
        return f"({to_canonical(node.x)} in [{', '.join(to_canonical(i) for i in node.items)}])"
    if isinstance(node, Between):
        return f"({to_canonical(node.x)} between {to_canonical(node.lo)} and {to_canonical(node.hi)})"
    if isinstance(node, And):
        return "(" + " && ".join(to_canonical(i) for i in node.items) + ")"
    if isinstance(node, Or):
        return "(" + " || ".join(to_canonical(i) for i in node.items) + ")"
    if isinstance(node, Call):
        return f"{node.name}({', '.join(to_canonical(a) for a in node.args)})"
    raise TypeError(f"unknown node {node!r}")
