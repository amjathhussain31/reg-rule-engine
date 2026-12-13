"""Child process of `pdf.pdf_to_text` (P9.2 review M5): reads one PDF on stdin, writes one JSON answer on stdout.
Started with an empty environment and rlimits by the parent; never imported by the services themselves."""
from __future__ import annotations

import json
import sys


def main() -> int:
    from .parse import ParseError
    from .pdf import _pdf_to_text
    data = sys.stdin.buffer.read()
    try:
        text, marks, hidden = _pdf_to_text(data)
        out = {"ok": True, "text": text, "marks": marks, "hidden": hidden}
    except ParseError as e:
        out = {"ok": False, "error": str(e)}
    sys.stdout.write(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
