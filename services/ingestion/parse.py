"""Circular text -> clause tree with offsets (P4.2). Plain text and HTML; PDF is P4.1 (a decision about a library).

Rules that matter for the invariants:
- Clause text is a verbatim slice of the NORMALISED text: `normalised[start:end] == clause.text`, always (tested). The
  grounding check (invariant 2) compares obligation spans with clause text, so nothing may be rewritten after slicing.
- Normalisation is deliberately small and deterministic: line endings to "\\n", form feed to "\\n" (page breaks are
  recorded), Unicode NFC, trailing spaces trimmed. NFKC is NOT used: it would change characters (ligatures, widths).
- HTML: text inside script/style/head and inside elements hidden from a human reader (`hidden`, `aria-hidden`,
  `display:none`, `visibility:hidden`, `font-size:0`) is NOT part of any clause. It is returned in
  `ParseResult.hidden_text` so P4.3 can flag it; it never silently becomes an obligation source.
- Numbering understood: `1.`, `4.2`, `4.2.1`, `(a)`, `(i)`; `Section`/`Clause`/`Para` prefixes are accepted. Text before
  the first number is the clause `preamble`. A repeated number gets a `#2` suffix and a warning, never a collision.
"""
from __future__ import annotations

import hashlib
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date
from html.parser import HTMLParser

from services.registry.labels import Label
from services.registry.models import Circular, Clause

MAX_BYTES = 5_000_000


class ParseError(ValueError):
    pass


@dataclass(frozen=True)
class ClauseSpan:
    clause: Clause
    start: int
    end: int


@dataclass
class ParseResult:
    circular: Circular
    text: str                      # normalised text: offsets refer to this
    spans: list[ClauseSpan]
    page_breaks: list[int] = field(default_factory=list)   # offsets where a new page starts
    hidden_text: list[str] = field(default_factory=list)   # invisible HTML/PDF text; flagged by P4.3
    watermarks: list[str] = field(default_factory=list)    # rotated PDF stamps, e.g. "Withdrawn" (P4.3 status)
    warnings: list[str] = field(default_factory=list)


def normalise(raw: str) -> tuple[str, list[int]]:
    text = unicodedata.normalize("NFC", raw).replace("\r\n", "\n").replace("\r", "\n")
    out, pages, pos = [], [], 0
    for ch_line in text.split("\n"):
        # a form feed inside a line starts a new page at that point
        parts = ch_line.split("\f")
        for i, part in enumerate(parts):
            if i > 0:
                pages.append(pos)
            out.append(part.rstrip(" \t"))
            pos += len(out[-1])
            if i < len(parts) - 1:
                out.append("\n")
                pos += 1
        out.append("\n")
        pos += 1
    joined = "".join(out)
    return joined[:-1] if joined.endswith("\n") else joined, pages


_PREFIX = r"(?:(?:section|clause|para(?:graph)?|article)\s+)?"
# "4." / "4.2" / "4.2.1" / "Section 4" (a bare "2019" or "400001" is not a heading); "2.On" (no space) is accepted
_NUM = re.compile(rf"^\s*(?P<pre>{_PREFIX})(?P<n>\d{{1,3}}(?:\.\d{{1,3}})*)(?P<dot>\.?)(?=\s|$|[A-Z])", re.IGNORECASE)
# upper-case roman section headings such as "I. Paragraph 10" or "IV. Paragraph 56"
_UROMAN = re.compile(r"^\s*(?P<n>(?:XC|XL|L?X{0,3})(?:IX|IV|V?I{0,3}))\.(?=\s)")
# "(a)" .. "(z)", roman "(i)" .. "(xx)", "(1)" .. "(99)"; "(REs)" or "(UPI)" are not items
_PAREN = re.compile(r"^\s*\((?P<t>[a-zA-Z]|[ivxlc]{1,6}|\d{1,2})\)(?=\s|$)")
_ROMAN = re.compile(r"^(?=[ivxlc]+$)(i{1,3}|iv|v|vi{0,3}|ix|x{1,3}|xl|l)$")


@dataclass
class _Open:
    kind: str       # "num" | "alpha" | "roman"
    token: str      # "4.2" or "(b)"
    depth: int
    start: int


def _num_depth(n: str) -> int:
    return n.count(".") + 1


def parse_text(raw: str, circular_id: str, title: str, *, content_hash: str | None = None, label: Label = Label.PUBLIC,
               source_url: str | None = None, issued: date | None = None, effective_from: date | None = None,
               supersedes: list[str] | None = None, _hidden: list[str] | None = None) -> ParseResult:
    if len(raw.encode("utf-8", "surrogatepass")) > MAX_BYTES:
        raise ParseError("document too large")
    if "\x00" in raw:
        raise ParseError("document contains NUL characters")
    text, page_breaks = normalise(raw)
    if not text.strip():
        raise ParseError("document has no text")
    chash = content_hash or "sha256:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()

    # 1. find numbered line starts: (line_start, kind, token)
    marks: list[tuple[int, str, str, int]] = []
    pos = 0
    prev_alpha = ""
    for line in text.split("\n"):
        m = _NUM.match(line)
        if m and not (m.group("dot") or "." in m.group("n") or m.group("pre")):
            m = None
        u = None if m else _UROMAN.match(line)
        if u and not u.group("n"):
            u = None
        p = _PAREN.match(line)
        if m:
            marks.append((pos, "num", m.group("n"), m.end()))
        elif u:
            marks.append((pos, "num", u.group("n"), u.end()))
        elif p:
            t = p.group("t")
            kind = "roman" if (_ROMAN.match(t.lower()) and not (t.lower() == "i" and prev_alpha == "h")
                               and not (len(t) == 1 and t.lower() in "vxlc" and prev_alpha == chr(ord(t.lower()) - 1))
                               ) else "alpha"
            if t.isdigit():
                kind = "num_paren"
            marks.append((pos, kind, f"({t})", p.end()))
            if kind == "alpha":
                prev_alpha = t.lower()
        pos += len(line) + 1

    spans: list[ClauseSpan] = []
    warnings: list[str] = []
    used: dict[str, int] = {}

    def add(path: list[str], start: int, end: int, label_hint: str) -> None:
        body = text[start:end].rstrip("\n")
        if not body.strip():
            return
        cid_base = f"{circular_id}/{path[-1] if len(path) == 1 else _join(path)}"
        n = used.get(cid_base, 0) + 1
        used[cid_base] = n
        cid = cid_base if n == 1 else f"{cid_base}#{n}"
        if n > 1:
            warnings.append(f"numbering {label_hint!r} appears more than once; later one is {cid}")
        page = 1 + sum(1 for b in page_breaks if b <= start)
        spans.append(ClauseSpan(Clause(id=cid, circular_id=circular_id, path=path, text=body, page=page),
                                start, start + len(body)))

    # 2. build the tree with a stack
    first = marks[0][0] if marks else len(text)
    lead = text[:first]
    if lead.strip():
        s = len(lead) - len(lead.lstrip("\n"))
        add(["preamble"], s, first, "preamble")
    stack: list[_Open] = []
    bounds = [m[0] for m in marks] + [len(text)]
    paths: list[list[str]] = []
    for i, (start, kind, token, _) in enumerate(marks):
        end = bounds[i + 1]
        if kind == "num":
            d = _num_depth(token)
            while stack and not (stack[-1].kind == "num" and stack[-1].depth < d):
                stack.pop()
            parent = stack[-1].token if stack and token.startswith(stack[-1].token + ".") else None
            if parent is None:
                stack.clear()
            path = ([*paths_of(stack)] if parent else []) + [token]
            stack.append(_Open("num", token, d, start))
        else:
            if kind == "roman":
                while stack and stack[-1].kind == "roman":
                    stack.pop()
                if not (stack and stack[-1].kind in ("alpha", "num_paren")):
                    kind = "roman_top"  # (i), (ii) directly under a numbered clause: siblings, not nested
            rank = _level(kind)
            # an item of level `rank` closes items of the same or deeper level and attaches to the last numeric clause
            while stack and stack[-1].kind != "num" and _level(stack[-1].kind) >= rank:
                stack.pop()
            path = [*paths_of(stack)] + [token]
            stack.append(_Open(kind, token, 0, start))
        paths.append(path)
        add(path, start, end, token)

    circ = Circular(id=circular_id, source_url=source_url, content_hash=chash, title=title, issued=issued,
                    effective_from=effective_from, supersedes=supersedes or [], label=label,
                    clauses=[s.clause for s in spans])
    return ParseResult(circ, text, spans, page_breaks=page_breaks, hidden_text=list(_hidden or []), warnings=warnings)


def _level(kind: str) -> int:
    return {"num_paren": 1, "alpha": 1, "roman_top": 1, "roman": 2}.get(kind, 0)


def paths_of(stack: list[_Open]) -> list[str]:
    """Heading path of the open stack: numeric clauses collapse to their own dotted number's ancestors."""
    out: list[str] = []
    for o in stack:
        out.append(o.token)
    return out


def _join(path: list[str]) -> str:
    # ids look like CIR/4.2(b)(i): the deepest numeric clause, then parenthesised items appended without a separator
    nums = [p for p in path if not p.startswith("(")]
    return (nums[-1] if nums else "") + "".join(p for p in path if p.startswith("("))


# ---- HTML ---------------------------------------------------------------------------------------------------------
_BLOCK = {"p", "div", "li", "ul", "ol", "br", "tr", "table", "section", "article", "h1", "h2", "h3", "h4", "h5", "h6",
          "blockquote", "pre", "header", "footer", "dd", "dt", "dl"}
_SKIP = {"script", "style", "head", "template", "noscript"}
# Anything a human reader would not see (P9.2 review M2): display/visibility, zero size, zero opacity, white or
# transparent text (white-on-white), text pushed off screen, clipped boxes. Over-matching is the safe direction: the
# text is excluded from the clauses and the document is flagged for a human.
_HIDDEN_STYLE = re.compile(
    r"display\s*:\s*none|visibility\s*:\s*hidden|font-size\s*:\s*0(?:px|pt|em|rem|%)?\s*(?:;|$)"
    r"|opacity\s*:\s*0(?:\.0+)?\s*(?:;|$)|(?<![-\w])color\s*:\s*(?:#fff(?:fff)?\b|white\b|transparent\b"
    r"|rgba?\(\s*255\s*,\s*255\s*,\s*255)|(?:left|top|text-indent)\s*:\s*-\d{3,}"
    r"|clip(?:-path)?\s*:|(?:height|width)\s*:\s*0(?:px)?\s*;[^\"]*overflow\s*:\s*hidden",
    re.IGNORECASE)
_STYLE_BLOCK = re.compile(r"<style[^>]*>(.*?)</style>", re.IGNORECASE | re.DOTALL)
_CSS_RULE = re.compile(r"([^{}]+)\{([^{}]*)\}")
_VOID = {"br", "hr", "img", "input", "meta", "link"}


class _Html(HTMLParser):
    def __init__(self, hidden_selectors: frozenset[str] = frozenset()) -> None:
        super().__init__(convert_charrefs=True)
        self.hidden_selectors = hidden_selectors   # ".cls" and "#id" that a <style> block hides
        self.out: list[str] = []
        self.hidden: list[str] = []
        self._stack: list[tuple[str, bool, bool]] = []   # (tag, skip, hidden)
        self._hidden_buf: list[str] = []

    def _flag(self, tag: str, attrs) -> tuple[bool, bool]:
        a = {k: (v or "") for k, v in attrs}
        names = {"." + c for c in a.get("class", "").split()} | ({"#" + a["id"]} if a.get("id") else set())
        hidden = ("hidden" in a or a.get("aria-hidden", "").lower() == "true"
                  or bool(_HIDDEN_STYLE.search(a.get("style", ""))) or bool(names & self.hidden_selectors))
        return tag in _SKIP, hidden

    def handle_starttag(self, tag, attrs):
        skip, hidden = self._flag(tag, attrs)
        if tag in _BLOCK:
            self.out.append("\n")
        if tag not in _VOID:
            self._stack.append((tag, skip, hidden))

    def handle_startendtag(self, tag, attrs):
        if tag in _BLOCK:
            self.out.append("\n")

    def handle_endtag(self, tag):
        if tag in _BLOCK:
            self.out.append("\n")
        for i in range(len(self._stack) - 1, -1, -1):
            if self._stack[i][0] == tag:
                was_hidden = self._stack[i][2] and not any(s[2] for s in self._stack[:i])
                del self._stack[i:]
                if was_hidden and self._hidden_buf:
                    self.hidden.append(" ".join("".join(self._hidden_buf).split()))
                    self._hidden_buf = []
                break

    def handle_data(self, data):
        if any(s[1] for s in self._stack):
            return
        if any(s[2] for s in self._stack):
            self._hidden_buf.append(data)
            return
        self.out.append(data)


def _hidden_selectors(html: str) -> frozenset[str]:
    out: set[str] = set()
    for block in _STYLE_BLOCK.findall(html):
        for sel, body in _CSS_RULE.findall(block):
            if _HIDDEN_STYLE.search(body.strip() + ";"):
                out |= set(re.findall(r"[.#][A-Za-z_][\w-]*", sel))
    return frozenset(out)


def html_to_text(html: str) -> tuple[str, list[str]]:
    p = _Html(_hidden_selectors(html))
    p.feed(html)
    p.close()
    text = "".join(p.out)
    lines = [" ".join(line.split()) for line in text.split("\n")]
    return "\n".join(line for line in lines if line), [h for h in p.hidden if h]


def parse_html(html: str, circular_id: str, title: str, **kw) -> ParseResult:
    if len(html.encode("utf-8", "surrogatepass")) > MAX_BYTES:
        raise ParseError("document too large")
    text, hidden = html_to_text(html)
    kw.setdefault("content_hash", "sha256:" + hashlib.sha256(html.encode("utf-8")).hexdigest())
    return parse_text(text, circular_id, title, _hidden=hidden, **kw)
