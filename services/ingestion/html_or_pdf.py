"""Pick the parser from the bytes: PDF (magic number), HTML (a tag near the start), else plain UTF-8 text."""
from __future__ import annotations

import re

from .parse import ParseError, ParseResult, parse_html, parse_text
from .pdf import parse_pdf

_HTML = re.compile(rb"^\s*(<!doctype html|<html|<body|<div|<p[ >])", re.I)


def parse_document(data: bytes, circular_id: str, title: str, source_name: str = "") -> ParseResult:
    if data.startswith(b"%PDF-"):
        return parse_pdf(data, circular_id, title)
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise ParseError("document is neither PDF nor UTF-8 text") from None
    if _HTML.match(data[:200]) or source_name.lower().endswith((".html", ".htm")):
        return parse_html(text, circular_id, title)
    return parse_text(text, circular_id, title)
