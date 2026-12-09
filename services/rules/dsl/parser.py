"""Recursive-descent parser for the DSL v1 expression subset.

Grammar (EBNF):

    expr       := or
    or         := and ( '||' and )*
    and        := not ( '&&' not )*
    not        := '!' not | comparison
    comparison := sum [ CMP sum | 'in' list | 'between' sum 'and' sum ]
    sum        := product ( ('+' | '-') product )*
    product    := unary ( '*' unary )*
    unary      := '-' unary | atom
    atom       := NUMBER | STRING | 'true' | 'false'
                | NAME '(' [ expr ( ',' expr )* ] ')'
                | FIELD | '(' expr ')'
    list       := '[' literal ( ',' literal )* ']'

Deliberately absent: division, regular expressions, assignment, loops, user
functions, string escapes. Comparison is non-associative (`a < b < c` is an
error). Strings are single-quoted and cannot contain a single quote.
"""
from __future__ import annotations

import re
from decimal import Decimal

from . import ast as A
from .fields import MAX_EXPR_CHARS, T

_TOKEN_RE = re.compile(
    r"""
    (?P<ws>\s+)
  | (?P<num>\d+(?:\.\d+)?)
  | (?P<str>'[^'\n]*')
  | (?P<ident>[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*)
  | (?P<op>\|\||&&|==|!=|<=|>=|<|>|!|\+|-|\*|\(|\)|\[|\]|,)
    """,
    re.VERBOSE,
)

_KEYWORDS = {"in", "between", "and", "true", "false"}
_CMP = {"==", "!=", "<", "<=", ">", ">="}
_MAX_NEST = 60


def tokenize(text: str) -> list[tuple[str, str, int]]:
    if len(text) > MAX_EXPR_CHARS:
        raise A.ParseError(f"expression longer than {MAX_EXPR_CHARS} characters")
    tokens: list[tuple[str, str, int]] = []
    pos = 0
    while pos < len(text):
        m = _TOKEN_RE.match(text, pos)
        if not m:
            raise A.ParseError(f"unexpected character {text[pos]!r} at position {pos}")
        kind = m.lastgroup
        if kind != "ws":
            tokens.append((kind, m.group(), pos))
        pos = m.end()
    return tokens


class _Parser:
    def __init__(self, text: str):
        self.toks = tokenize(text)
        self.i = 0
        self.nest = 0

    # -- helpers ---------------------------------------------------------
    def peek(self):
        return self.toks[self.i] if self.i < len(self.toks) else (None, None, len(self.toks))

    def next(self):
        tok = self.peek()
        self.i += 1
        return tok

    def at_op(self, *ops) -> bool:
        k, v, _ = self.peek()
        return k == "op" and v in ops

    def at_kw(self, kw) -> bool:
        k, v, _ = self.peek()
        return k == "ident" and v == kw

    def expect_op(self, op):
        k, v, pos = self.next()
        if not (k == "op" and v == op):
            raise A.ParseError(f"expected {op!r} at token {pos}, found {v!r}")

    def enter(self):
        self.nest += 1
        if self.nest > _MAX_NEST:
            raise A.ParseError("expression nested too deeply")

    def leave(self):
        self.nest -= 1

    # -- grammar ---------------------------------------------------------
    def parse(self):
        node = self.or_()
        if self.i != len(self.toks):
            _, v, pos = self.peek()
            raise A.ParseError(f"unexpected token {v!r} at token {pos}")
        return node

    def or_(self):
        items = [self.and_()]
        while self.at_op("||"):
            self.next()
            items.append(self.and_())
        return items[0] if len(items) == 1 else A.Or(tuple(items))

    def and_(self):
        items = [self.not_()]
        while self.at_op("&&"):
            self.next()
            items.append(self.not_())
        return items[0] if len(items) == 1 else A.And(tuple(items))

    def not_(self):
        if self.at_op("!"):
            self.next()
            self.enter()
            try:
                return A.Not(self.not_())
            finally:
                self.leave()
        return self.comparison()

    def comparison(self):
        left = self.sum_()
        k, v, _ = self.peek()
        if k == "op" and v in _CMP:
            self.next()
            node = A.Cmp(v, left, self.sum_())
            if self.peek()[0] == "op" and self.peek()[1] in _CMP:
                raise A.ParseError("chained comparison is not allowed")
            return node
        if self.at_kw("in"):
            self.next()
            return A.In(left, self.list_())
        if self.at_kw("between"):
            self.next()
            lo = self.sum_()
            if not self.at_kw("and"):
                raise A.ParseError("expected 'and' in 'between' expression")
            self.next()
            return A.Between(left, lo, self.sum_())
        return left

    def list_(self):
        self.expect_op("[")
        items = [self.literal()]
        while self.at_op(","):
            self.next()
            items.append(self.literal())
        self.expect_op("]")
        return tuple(items)

    def literal(self):
        neg = False
        if self.at_op("-"):
            self.next()
            neg = True
        k, v, pos = self.next()
        if k == "num":
            d = Decimal(v)
            return A.Lit(-d if neg else d, T.NUM)
        if neg:
            raise A.ParseError(f"expected a number after '-' at token {pos}")
        if k == "str":
            return A.Lit(v[1:-1], T.STR)
        raise A.ParseError(f"expected a literal in list at token {pos}, found {v!r}")

    def sum_(self):
        node = self.product()
        while self.at_op("+", "-"):
            op = self.next()[1]
            node = A.Arith(op, node, self.product())
        return node

    def product(self):
        node = self.unary()
        while self.at_op("*"):
            self.next()
            node = A.Arith("*", node, self.unary())
        return node

    def unary(self):
        if self.at_op("-"):
            self.next()
            self.enter()
            try:
                return A.Neg(self.unary())
            finally:
                self.leave()
        return self.atom()

    def atom(self):
        k, v, pos = self.next()
        if k == "num":
            return A.Lit(Decimal(v), T.NUM)
        if k == "str":
            return A.Lit(v[1:-1], T.STR)
        if k == "ident":
            if v in ("true", "false"):
                return A.Lit(v == "true", T.BOOL)
            if v in _KEYWORDS:
                raise A.ParseError(f"keyword {v!r} used as a value at token {pos}")
            if self.at_op("("):
                if "." in v:
                    raise A.ParseError(f"function name {v!r} must not contain '.'")
                self.next()
                args = []
                if not self.at_op(")"):
                    args.append(self.or_())
                    while self.at_op(","):
                        self.next()
                        args.append(self.or_())
                self.expect_op(")")
                return A.Call(v, tuple(args))
            return A.Field(v)
        if k == "op" and v == "(":
            self.enter()
            try:
                node = self.or_()
                self.expect_op(")")
            finally:
                self.leave()
            return node
        raise A.ParseError(f"unexpected token {v!r} at token {pos}")


def parse_expression(text: str):
    """Parse text into an AST. Raises ParseError on any deviation from the grammar."""
    if not isinstance(text, str) or not text.strip():
        raise A.ParseError("empty expression")
    return _Parser(text).parse()
