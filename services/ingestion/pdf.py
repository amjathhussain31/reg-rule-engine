"""PDF input for the clause parser (P4.1: pdfplumber, MIT; owner decision 2026-12-11).

Text a reader would not take as the circular's body is kept OUT of the clauses and reported separately:
- **watermarks**: rotated text (e.g. RBI stamps such as "Withdrawn" or "Subsumed in ... circular ... dated ...").
  They are returned line by line in `ParseResult.watermarks` and drive the status of the circular (P4.3).
- **hidden text**: white or near-invisible glyphs, glyphs smaller than 2 pt, or glyphs outside the page box. They go to
  `ParseResult.hidden_text` so P4.3 can flag them (a prompt-injection route); they never become an obligation source.
Pages are joined with a form feed, so clause page numbers come from the PDF pages.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import subprocess
import sys

try:    # imported here, not in the fork hook: an import between fork and exec can deadlock with other threads
    import resource
except ImportError:  # pragma: no cover - Windows
    resource = None

import pdfplumber

from .parse import MAX_BYTES, ParseError, ParseResult, parse_text

MAX_PAGES = 300
MIN_VISIBLE_SIZE = 2.0


def _rotated(ch: dict) -> bool:
    m = ch.get("matrix")
    return m is not None and (abs(m[1]) > 1e-6 or abs(m[2]) > 1e-6)


def _invisible(ch: dict, page) -> bool:
    col = ch.get("non_stroking_color")
    vals = tuple(col) if isinstance(col, (list, tuple)) else ((col,) if isinstance(col, (int, float)) else ())
    white = bool(vals) and (
        (len(vals) in (1, 3) and all(v >= 0.95 for v in vals))         # gray or RGB white
        or (len(vals) == 4 and all(v <= 0.05 for v in vals)))          # CMYK white
    tiny = ch.get("size", 12) < MIN_VISIBLE_SIZE
    outside = ch["x1"] < 0 or ch["x0"] > page.width or ch["bottom"] < 0 or ch["top"] > page.height
    return white or tiny or outside or ch.get("render_mode") == 3       # render mode 3 = invisible text


def _watermark_lines(chars: list[dict]) -> list[str]:
    """Rotated glyphs grouped into lines along their baseline, each line read left to right."""
    if not chars:
        return []
    chars = sorted(chars, key=lambda c: c["x0"] + c["top"])
    groups: list[list[dict]] = [[chars[0]]]
    for c in chars[1:]:
        prev = groups[-1][-1]
        if (c["x0"] + c["top"]) - (prev["x0"] + prev["top"]) > 0.5 * max(c["size"], prev["size"]):
            groups.append([])
        groups[-1].append(c)
    out = []
    for g in groups:
        text = " ".join("".join(c["text"] for c in sorted(g, key=lambda c: c["x0"])).split())
        if text:
            out.append(text)
    return out


def _pdf_to_text(data: bytes) -> tuple[str, list[str], list[str]]:
    """(body text with \\f between pages, watermark lines, hidden text snippets). Runs INSIDE the bounded child."""
    if len(data) > MAX_BYTES * 10:
        raise ParseError("document too large")
    if not data.startswith(b"%PDF-"):
        raise ParseError("not a PDF")
    pages, marks, hidden = [], [], []
    try:
        with pdfplumber.open(io.BytesIO(data)) as pdf:
            if len(pdf.pages) > MAX_PAGES:
                raise ParseError("too many pages")
            for page in pdf.pages:
                rot = [c for c in page.chars if _rotated(c)]
                inv = [c for c in page.chars if not _rotated(c) and _invisible(c, page)]
                body = page.filter(lambda o, pg=page: o.get("object_type") != "char"
                                   or not (_rotated(o) or _invisible(o, pg)))
                pages.append(body.extract_text() or "")
                for line in _watermark_lines(rot):
                    if line not in marks:
                        marks.append(line)
                if inv:
                    snippet = " ".join("".join(c["text"] for c in inv).split())
                    if snippet:
                        hidden.append(snippet[:2000])
    except ParseError:
        raise
    except Exception as e:  # malformed PDF: never leak parser internals, never half-parse
        raise ParseError(f"unreadable PDF ({type(e).__name__})") from None
    return "\f".join(pages), marks, hidden


MAX_OUT = 20_000_000


def _communicate_capped(proc, data: bytes, timeout: float, cap: int):
    """Feed stdin, read at most `cap` bytes of stdout, kill the child on timeout or overflow."""
    import select
    import threading
    import time
    deadline = time.monotonic() + timeout
    def feed():
        try:
            proc.stdin.write(data)
            proc.stdin.close()
        except OSError:   # the child died early (limit hit): its exit code tells the story
            pass
    threading.Thread(target=feed, daemon=True).start()
    chunks, total = [], 0
    try:
        while True:
            left = deadline - time.monotonic()
            # wait for output only until the deadline: a bare read1() blocks for as long as the child is silent, so a
            # slow hostile PDF that prints nothing was never stopped by the time limit (found 2026-12-16 under load)
            if left <= 0 or not select.select([proc.stdout], [], [], left)[0]:
                raise subprocess.TimeoutExpired(proc.args, timeout)
            chunk = proc.stdout.read1(65536)
            if not chunk:
                break
            total += len(chunk)
            if total > cap:
                proc.kill()
                proc.wait()
                return None, None
            chunks.append(chunk)
        proc.wait(timeout=max(0.1, deadline - time.monotonic()))
    except BaseException:
        proc.kill()
        proc.wait()
        raise
    return b"".join(chunks), None


def pdf_to_text(data: bytes, *, timeout_s: float | None = None,
                mem_mb: int | None = None) -> tuple[str, list[str], list[str]]:
    """Parse in a child process with a wall-clock limit, a CPU limit and an address-space limit (P9.2 review M5): a
    hostile PDF can only kill its own child, which becomes a `ParseError`. The child gets an empty environment (no
    keys, no tokens) and only the document bytes on stdin. Limits: PDF_PARSE_TIMEOUT_S (60), PDF_PARSE_MEM_MB (2048).
    The memory and CPU limits use `resource` (Linux, macOS); elsewhere only the wall-clock limit applies."""
    if len(data) > MAX_BYTES * 10:
        raise ParseError("document too large")
    if not data.startswith(b"%PDF-"):
        raise ParseError("not a PDF")
    timeout = float(timeout_s if timeout_s is not None else os.environ.get("PDF_PARSE_TIMEOUT_S", "60"))
    mem = int(mem_mb if mem_mb is not None else os.environ.get("PDF_PARSE_MEM_MB", "2048"))

    def limits():  # pragma: no cover - runs in the child between fork and exec
        try:
            resource.setrlimit(resource.RLIMIT_AS, (mem * 2**20, mem * 2**20))
            cpu = int(timeout) + 1
            resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu))
        except (ImportError, ValueError, OSError):
            pass
    try:
        proc = subprocess.Popen([sys.executable, "-I", "-m", "services.ingestion.pdf_worker"],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                env={"PYTHONHASHSEED": "0"},
                                preexec_fn=limits if resource is not None and os.name == "posix" else None)  # noqa: PLW1509
    except OSError as e:
        raise ParseError(f"PDF parser could not start ({type(e).__name__})") from None
    try:
        # stdout is read with a hard byte cap, so a decompression bomb cannot fill the parent's memory
        stdout, _ = _communicate_capped(proc, data, timeout, MAX_OUT)
    except subprocess.TimeoutExpired:
        raise ParseError("PDF parsing exceeded the time limit") from None
    if proc.returncode != 0 or stdout is None:
        raise ParseError("PDF parsing failed or exceeded its resource limits")
    try:
        out = json.loads(stdout)
    except ValueError:
        raise ParseError("PDF parser returned an unreadable answer") from None
    if not out.get("ok"):
        raise ParseError(str(out.get("error", "unreadable PDF"))[:200])
    return out["text"], list(out["marks"]), list(out["hidden"])


def parse_pdf(data: bytes, circular_id: str, title: str, **kw) -> ParseResult:
    text, marks, hidden = pdf_to_text(data)
    kw.setdefault("content_hash", "sha256:" + hashlib.sha256(data).hexdigest())
    r = parse_text(text, circular_id, title, _hidden=hidden, **kw)
    r.watermarks = marks
    return r
