"""Build a tiny one-page PDF by hand (no PDF-writing dependency) for ingestion tests."""


def make_pdf(lines: list[tuple[str, str]]) -> bytes:
    """lines: (operators, text) pairs, e.g. ("0 g 12", "1. Visible") or ("1 1 1 rg 12", "hidden")."""
    ops = ["BT", "/F1 12 Tf", "72 720 Td", "14 TL"]
    for style, text in lines:
        parts = style.split()
        size = parts[-1]
        colour = " ".join(parts[:-1])
        safe = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        ops += [f"{colour}", f"/F1 {size} Tf", f"({safe}) Tj", "T*"]
    ops.append("ET")
    stream = "\n".join(ops).encode("latin-1")
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R"
        b" /Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, o in enumerate(objs, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + o + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    for off in offsets:
        out += b"%010d 00000 n \n" % off
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref)
    return bytes(out)
