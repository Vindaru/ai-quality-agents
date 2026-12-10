"""Write and read PDFs for the RAG bot.

``write_pdf`` is a minimal text-only PDF writer (Helvetica, one compressed content stream per
page). It has no dependencies and gives byte-identical output for the same input, so the
synthetic manual is reproducible. ``read_pdf`` uses pypdf and works on any text PDF; a scanned
PDF has no text layer and needs OCR first.
"""

from __future__ import annotations

import zlib
from pathlib import Path

PAGE_W, PAGE_H = 612, 792  # US Letter, points
MARGIN_X, TOP, LEADING = 54, 750, 14
FONT_SIZE, HEADING_SIZE = 9.5, 11


def _escape(text: str) -> str:
    safe = text.encode("latin-1", "replace").decode("latin-1")
    return safe.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _page_stream(lines: list[tuple[str, bool]]) -> bytes:
    """``lines`` are (text, bold); an empty text is a blank line."""
    ops = ["BT"]
    y = TOP
    for text, bold in lines:
        if text:
            font, size = ("/F2", HEADING_SIZE) if bold else ("/F1", FONT_SIZE)
            ops.append(f"{font} {size} Tf 1 0 0 1 {MARGIN_X} {y} Tm ({_escape(text)}) Tj")
        y -= LEADING
    ops.append("ET")
    return "\n".join(ops).encode("latin-1")


def write_pdf(pages: list[list[tuple[str, bool]]], path: Path, title: str = "") -> Path:
    """Write one PDF page per entry of ``pages``. Deterministic: no timestamps, no ids."""
    objects: list[bytes] = []  # object n is objects[n - 1]

    def add(body: bytes) -> int:
        objects.append(body)
        return len(objects)

    catalog = add(b"")  # filled in once the page tree exists
    tree = add(b"")
    font = add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>")
    bold = add(
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>"
    )
    kids = []
    for lines in pages:
        data = zlib.compress(_page_stream(lines), 6)
        stream = add(
            b"<< /Length %d /Filter /FlateDecode >>\nstream\n" % len(data) + data + b"\nendstream"
        )
        kids.append(
            add(
                (
                    f"<< /Type /Page /Parent {tree} 0 R /MediaBox [0 0 {PAGE_W} {PAGE_H}] "
                    f"/Resources << /Font << /F1 {font} 0 R /F2 {bold} 0 R >> >> "
                    f"/Contents {stream} 0 R >>"
                ).encode()
            )
        )
    objects[tree - 1] = (
        f"<< /Type /Pages /Kids [{' '.join(f'{k} 0 R' for k in kids)}] /Count {len(kids)} >>"
    ).encode()
    objects[catalog - 1] = f"<< /Type /Catalog /Pages {tree} 0 R >>".encode()
    info = add(f"<< /Title ({_escape(title)}) /Producer (aiq) >>".encode())

    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for n, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % n + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % off for off in offsets)
    out += b"trailer\n<< /Size %d /Root %d 0 R /Info %d 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (
        len(objects) + 1,
        catalog,
        info,
        xref,
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(bytes(out))
    return path


def read_pdf(path: Path) -> list[str]:
    """The text of each page, in order. Raises if the PDF has no text layer at all."""
    from pypdf import PdfReader

    pages = [page.extract_text() or "" for page in PdfReader(str(path)).pages]
    if pages and not any(p.strip() for p in pages):
        raise ValueError(f"{path} has no extractable text (scanned? run OCR first)")
    return pages
