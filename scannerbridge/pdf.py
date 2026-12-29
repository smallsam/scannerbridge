"""Writes a PDF page by page to disk: a full feeder at 600 dpi would not fit in a small computer's memory.

After ``scansnap.core.pdf`` of ScanSnack (MIT, Copyright (c) 2026 elte0), which makes the whole PDF in memory.
"""

from __future__ import annotations

import os
from pathlib import Path

from scansnap.core.pdf import jpeg_info


class PdfWriter:
    """Each page is one JPEG, embedded unchanged. Objects 1 and 2 are the catalog and the page list."""

    def __init__(self, path: Path):
        self.file = path.open("wb")
        self.offsets: dict[int, int] = {}
        self.kids: list[int] = []
        self.next = 3
        self.file.write(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")

    def _add(self, number: int, *parts: bytes) -> None:
        self.offsets[number] = self.file.tell()
        self.file.write(b"%d 0 obj\n" % number)
        for part in parts:
            self.file.write(part)
        self.file.write(b"\nendobj\n")

    def add(self, jpeg: bytes, dpi: int) -> None:
        w, h, channels = jpeg_info(jpeg)
        space = {1: b"/DeviceGray", 3: b"/DeviceRGB", 4: b"/DeviceCMYK"}[channels]
        image, content, page = self.next, self.next + 1, self.next + 2
        self.next += 3
        self._add(
            image,
            b"<< /Type /XObject /Subtype /Image /Width %d /Height %d /ColorSpace %s /BitsPerComponent 8 "
            b"/Filter /DCTDecode /Length %d >>\nstream\n" % (w, h, space, len(jpeg)),
            jpeg,
            b"\nendstream",
        )
        pw, ph = w * 72 / dpi, h * 72 / dpi
        draw = b"q %.2f 0 0 %.2f 0 0 cm /Im0 Do Q" % (pw, ph)
        self._add(content, b"<< /Length %d >>\nstream\n" % len(draw), draw, b"\nendstream")
        self._add(
            page,
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 %.2f %.2f] /Resources << /XObject << /Im0 %d 0 R >> >> "
            b"/Contents %d 0 R >>" % (pw, ph, image, content),
        )
        self.kids.append(page)

    def finish(self) -> None:
        self._add(1, b"<< /Type /Catalog /Pages 2 0 R >>")
        kids = b" ".join(b"%d 0 R" % k for k in self.kids)
        self._add(2, b"<< /Type /Pages /Kids [", kids, b"] /Count %d >>" % len(self.kids))
        start = self.file.tell()
        self.file.write(b"xref\n0 %d\n0000000000 65535 f \n" % self.next)
        for n in range(1, self.next):
            self.file.write(b"%010d 00000 n \n" % self.offsets[n])
        self.file.write(b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (self.next, start))
        self.file.flush()
        os.fsync(self.file.fileno())
        self.file.close()
