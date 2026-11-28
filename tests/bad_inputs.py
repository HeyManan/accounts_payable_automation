"""Test helper: files an AP inbox can receive that are not clean text PDFs.

- `make_scan`: a real invoice rendered to an image and saved as an image-only PDF (no text
  layer), as a scanner would produce.
- `make_password_protected`: a PDF with a Standard security handler whose user password is
  not empty, so it cannot be opened without the password.
- `make_damaged`: starts like a PDF but has no readable structure.
- `make_empty`, `make_not_pdf`: a 0-byte file, a text file.

Never writes to the source folders: the caller passes a destination in tmp_path.
"""

from __future__ import annotations

from pathlib import Path

import pypdfium2 as pdfium

SCAN_SCALE = 1.5          # render scale (1 = 72 dpi)
SCAN_RESOLUTION = 108.0   # dpi written into the image PDF (72 * SCAN_SCALE)


def make_scan(source: Path, target: Path) -> Path:
    """Every page of `source` as an image, in one image-only PDF at `target`."""
    doc = pdfium.PdfDocument(source)
    try:
        images = [doc[i].render(scale=SCAN_SCALE).to_pil().convert("RGB") for i in range(len(doc))]
    finally:
        doc.close()
    images[0].save(target, "PDF", resolution=SCAN_RESOLUTION, save_all=True,
                   append_images=images[1:])
    return target


def _pdf(objects: list[bytes], trailer: bytes) -> bytes:
    """A PDF file from object bodies (numbered from 1) with a correct xref table."""
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (number, body)
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    for offset in offsets:
        out += b"%010d 00000 n \n" % offset
    out += b"trailer\n<< /Size %d %s >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, trailer, xref)
    return bytes(out)


def make_password_protected(target: Path) -> Path:
    """A one-page PDF encrypted (RC4, revision 2) with a user password we do not have: the
    /U entry does not match the empty password, so a reader must ask for one."""
    file_id = b"<" + b"ab" * 16 + b">"
    target.write_bytes(_pdf(
        [b"<< /Type /Catalog /Pages 2 0 R >>",
         b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
         b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] >>",
         b"<< /Filter /Standard /V 1 /R 2 /Length 40 /P -4 /O <" + b"11" * 32
         + b"> /U <" + b"22" * 32 + b"> >>"],
        b"/Root 1 0 R /Encrypt 4 0 R /ID [" + file_id + b" " + file_id + b"]"))
    return target


def make_damaged(target: Path) -> Path:
    target.write_bytes(b"%PDF-1.7\n\x00\x01 this file was cut off in transit \xff\xfe")
    return target


def make_empty(target: Path) -> Path:
    target.write_bytes(b"")
    return target


def make_not_pdf(target: Path, text: str = "Please find our invoice attached.\n") -> Path:
    target.write_text(text, encoding="utf-8")
    return target
