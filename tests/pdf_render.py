"""Test helper: re-render a real contract PDF with edits, keeping word positions and fonts.

The PO index tests need documents that differ from the originals in one detail (a total,
a vendor ID, a status). Rather than mocking text extraction, this reads the words of a
real PDF with pdfplumber, applies an edit to the word list, and writes a new, minimal PDF
that places each run of words at its original position in its original standard font.
The parser under test then reads the new file through the normal pdfplumber path.

Only the base-14 fonts the templates use (Helvetica family) are supported. Never writes to
the source folder: the caller passes a destination in tmp_path.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pdfplumber

Word = dict[str, Any]  # text, x0, x1, top, fontname, size
Edit = Callable[[list[Word]], list[Word]]

# Words closer than this (points) were separated by a space in the original: render them
# as one string so pdfplumber splits them on the space again.
_RUN_GAP = 4.0


def read_words(path: Path) -> tuple[float, float, list[Word]]:
    """(page width, page height, words of page 1) with fonts and sizes."""
    with pdfplumber.open(path) as pdf:
        page = pdf.pages[0]
        words = page.extract_words(extra_attrs=["fontname", "size"])
        return float(page.width), float(page.height), [dict(w) for w in words]


def _runs(words: list[Word]) -> list[Word]:
    """Merge words on one line that are one space apart, in the same font and size."""
    runs: list[Word] = []
    for w in sorted(words, key=lambda w: (round(w["top"], 1), w["x0"])):
        last = runs[-1] if runs else None
        if (
            last is not None
            and abs(last["top"] - w["top"]) < 0.5
            and last["fontname"] == w["fontname"]
            and last["size"] == w["size"]
            and 0 <= w["x0"] - last["x1"] < _RUN_GAP
        ):
            last["text"] += " " + w["text"]
            last["x1"] = w["x1"]
        else:
            runs.append(dict(w))
    return runs


def _escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def write_pdf(path: Path, width: float, height: float, words: list[Word]) -> None:
    """Write a one-page PDF placing each word run at (x0, top) in its base-14 font."""
    fonts: dict[str, str] = {}
    ops: list[str] = []
    for run in _runs(words):
        ref = fonts.setdefault(run["fontname"], f"F{len(fonts) + 1}")
        size = float(run["size"])
        # pdfminer puts a Helvetica glyph's top at baseline + ascent (718/1000 of the size)
        # for these files; invert that so the rendered top matches the original top.
        baseline = height - run["top"] - size * 0.718
        ops.append(
            f"BT /{ref} {size:.2f} Tf {run['x0']:.3f} {baseline:.3f} Td ({_escape(run['text'])}) Tj ET"
        )
    content = "\n".join(ops).encode("latin-1")
    font_objs = {
        ref: f"<< /Type /Font /Subtype /Type1 /BaseFont /{name} /Encoding /WinAnsiEncoding >>"
        for name, ref in fonts.items()
    }
    font_ids = {ref: 5 + i for i, ref in enumerate(font_objs)}
    resources = " ".join(f"/{ref} {oid} 0 R" for ref, oid in font_ids.items())
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {width:.0f} {height:.0f}] "
            f"/Resources << /Font << {resources} >> >> /Contents 4 0 R >>"
        ).encode("latin-1"),
        b"<< /Length " + str(len(content)).encode() + b" >>\nstream\n" + content + b"\nendstream",
        *[font_objs[ref].encode("latin-1") for ref in font_ids],
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{o:010d} 00000 n \n".encode() for o in offsets)
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    path.write_bytes(bytes(out))


def rewrite_pdf(src: Path, dst: Path, edit: Edit | None = None) -> Path:
    """Copy src to dst through the renderer, applying edit to the word list first."""
    width, height, words = read_words(src)
    write_pdf(dst, width, height, edit(words) if edit else words)
    return dst


# ---------------------------------------------------------------------------
# Edits
# ---------------------------------------------------------------------------


def replace_word(old: str, new: str, nth: int | None = None) -> Edit:
    """Replace a word's text (every occurrence, or only the nth, counting from 0)."""

    def edit(words: list[Word]) -> list[Word]:
        hits = [i for i, w in enumerate(words) if w["text"] == old]
        assert hits, f"word {old!r} not in the document"
        targets = hits if nth is None else [hits[nth]]
        return [{**w, "text": new} if i in targets else w for i, w in enumerate(words)]

    return edit


def drop_line_starting(first: str) -> Edit:
    """Remove the whole line whose first word is `first`."""

    def edit(words: list[Word]) -> list[Word]:
        tops = {round(w["top"], 1) for w in words if w["text"] == first}
        assert tops, f"no line starts with {first!r}"
        return [w for w in words if round(w["top"], 1) not in tops]

    return edit


def chain(*edits: Edit) -> Edit:
    def edit(words: list[Word]) -> list[Word]:
        for e in edits:
            words = e(words)
        return words

    return edit
