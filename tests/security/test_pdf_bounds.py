"""P9.2 review M5: a PDF is parsed in a child process with a time limit and a memory limit, with no secrets in its
environment. A hostile document can only kill the child; the parent gets a ParseError."""
import sys
from pathlib import Path

import pytest

from services.ingestion import pdf
from services.ingestion.parse import ParseError

SAMPLE = Path(__file__).resolve().parents[2] / "samples" / "rbi" / "emandate-framework-2026.pdf"
posix_only = pytest.mark.skipif(not sys.platform.startswith(("linux", "darwin")), reason="needs resource limits")


def test_a_normal_circular_parses_the_same_through_the_child():
    data = SAMPLE.read_bytes()
    child = pdf.pdf_to_text(data)
    direct = pdf._pdf_to_text(data)
    assert child == direct and child[0].strip()


def test_the_time_limit_stops_a_slow_parse():
    with pytest.raises(ParseError, match="time limit"):
        pdf.pdf_to_text(SAMPLE.read_bytes(), timeout_s=0.01)


@posix_only
def test_the_memory_limit_stops_a_greedy_parse_and_the_parent_survives():
    with pytest.raises(ParseError, match="resource limits|MemoryError"):
        pdf.pdf_to_text(SAMPLE.read_bytes(), mem_mb=64, timeout_s=60)
    assert pdf.pdf_to_text(SAMPLE.read_bytes())[0]          # the next document is unaffected


def test_the_child_environment_holds_no_secrets(monkeypatch):
    seen = {}
    real = pdf.subprocess.Popen

    def spy(*a, **kw):
        seen.update(kw["env"])
        return real(*a, **kw)
    monkeypatch.setenv("LLM_API_KEY", "should-not-leak")
    monkeypatch.setattr(pdf.subprocess, "Popen", spy)
    pdf.pdf_to_text(SAMPLE.read_bytes())
    assert set(seen) == {"PYTHONHASHSEED"}


def test_garbage_and_oversize_are_refused_before_a_child_starts():
    for bad in (b"hello", b"%PDF-1.7\n garbage"):
        with pytest.raises(ParseError):
            pdf.pdf_to_text(bad)
    with pytest.raises(ParseError, match="too large"):
        pdf.pdf_to_text(b"%PDF-" + b"0" * 60_000_000)
