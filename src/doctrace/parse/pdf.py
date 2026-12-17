"""Open a PDF once and collect everything the checks need.

Nothing here judges the document; it only records facts: words with their font
and position, white boxes drawn on the page, file structure and metadata.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from pathlib import Path

import pymupdf

log = logging.getLogger(__name__)

Rect = tuple[float, float, float, float]


@dataclass
class Word:
    text: str
    page: int
    bbox: Rect
    font: str = ""
    size: float = 0.0
    order: int = 0  # position in the page's content stream (later = drawn on top)

    @property
    def xc(self) -> float:
        return (self.bbox[0] + self.bbox[2]) / 2

    @property
    def yc(self) -> float:
        return (self.bbox[1] + self.bbox[3]) / 2


@dataclass
class ParsedDoc:
    name: str
    data: bytes
    ok: bool = True
    error: str = ""
    page_count: int = 0
    page_sizes: list[tuple[float, float]] = field(default_factory=list)
    metadata: dict[str, str] = field(default_factory=dict)
    xmp: str = ""
    encryption: str = ""
    needs_password: bool = False
    words: list[list[Word]] = field(default_factory=list)  # per page
    white_boxes: list[list[Rect]] = field(default_factory=list)  # per page
    fonts: list[set[str]] = field(default_factory=list)  # base font names per page
    font_objects: list[list[tuple[int, str]]] = field(default_factory=list)  # (xref, name)
    streams: list[int] = field(default_factory=list)  # content streams per page
    eof_offsets: list[int] = field(default_factory=list)  # byte offset just after each %%EOF
    xref_stream: bool = False
    object_count: int = 0
    password_used: str | None = None
    ocr: bool = False  # words were read from page images, so fonts and write order are unknown
    tilt: dict[int, float] = field(default_factory=dict)  # slope removed from each scanned page

    @property
    def has_text(self) -> bool:
        return any(self.words)

    @property
    def revisions(self) -> int:
        return max(1, len(self.eof_offsets))

    def printed(self, page: int, box: Rect) -> Rect:
        """Where a box sits on the page as printed, before a scan's tilt was removed."""
        d = self.tilt.get(page, 0.0) * (box[0] + box[2]) / 2
        return box[0], box[1] + d, box[2], box[3] + d

    def text(self) -> str:
        return "\n".join(" ".join(w.text for w in page) for page in self.words)


def _strip_subset(name: str) -> str:
    """'ABCDEF+Helvetica' -> 'Helvetica'."""
    return name.split("+", 1)[1] if re.match(r"^[A-Z]{6}\+", name) else name


def _eof_offsets(data: bytes) -> list[int]:
    offsets = []
    for m in re.finditer(rb"%%EOF", data):
        end = m.end()
        while end < len(data) and data[end : end + 1] in (b"\r", b"\n"):
            end += 1
        offsets.append(end)
    return offsets


def open_pdf(data: bytes, passwords: tuple[str, ...] | list[str] = ()) -> tuple[
    pymupdf.Document | None, str | None, bool
]:
    """Open bytes as a PDF, trying passwords. Returns (doc, password_used, needed_password)."""
    try:
        doc = pymupdf.open(stream=data, filetype="pdf")
    except Exception as exc:  # noqa: BLE001 - any parse failure means "cannot open"
        log.info("cannot open PDF: %s", type(exc).__name__)
        return None, None, False
    if not doc.needs_pass:
        return doc, None, False
    for pw in passwords:
        if doc.authenticate(pw):
            return doc, pw, True
    return None, None, True


def _words_with_fonts(page: pymupdf.Page, page_no: int) -> list[Word]:
    spans = []
    for block in page.get_text("dict")["blocks"]:
        for line in block.get("lines", []):
            for span in line["spans"]:
                font = _strip_subset(span["font"])
                spans.append((pymupdf.Rect(span["bbox"]), font, span["size"]))
    out = []
    for i, w in enumerate(page.get_text("words", sort=False)):
        rect = pymupdf.Rect(w[:4])
        centre = (rect.tl + rect.br) / 2
        font, size = "", 0.0
        for srect, sfont, ssize in spans:
            if centre in srect:
                font, size = sfont, ssize  # last match wins: spans drawn later sit on top
        out.append(Word(w[4], page_no, tuple(rect), font, round(size, 2), i))
    return out


def _white_boxes(page: pymupdf.Page) -> list[Rect]:
    boxes = []
    for d in page.get_drawings():
        fill = d.get("fill")
        rect = d.get("rect")
        if fill and rect is not None and all(c > 0.97 for c in fill[:3]):
            r = pymupdf.Rect(rect)
            # ignore page-sized backgrounds
            if r.width < page.rect.width * 0.9 and r.height < page.rect.height * 0.9:
                boxes.append(tuple(r))
    return boxes


def parse_pdf(
    source: str | Path | bytes, passwords: tuple[str, ...] | list[str] = (), name: str = ""
) -> ParsedDoc:
    """Parse a PDF from a path or bytes. Never raises; check `.ok` and `.error`."""
    if isinstance(source, (str, Path)):
        data = Path(source).read_bytes()
        name = name or Path(source).name
    else:
        data = source
    if data[:3] == b"\xff\xd8\xff" or data[:8] == b"\x89PNG\r\n\x1a\n":  # a photo or screenshot
        try:
            with pymupdf.open(stream=data) as img:
                data = img.convert_to_pdf()
        except Exception as exc:  # noqa: BLE001 - reported below as a file that can't open
            log.info("cannot read image: %s", type(exc).__name__)
    pd = ParsedDoc(name=name or "upload.pdf", data=data)
    pd.eof_offsets = _eof_offsets(data)
    pd.xref_stream = bool(re.search(rb"/Type\s*/XRef", data))

    doc, pw, needed = open_pdf(data, passwords)
    pd.needs_password = needed
    pd.password_used = pw
    if doc is None:
        pd.ok = False
        pd.error = "locked: password needed" if needed else "cannot open as a PDF"
        return pd

    with doc:
        pd.page_count = doc.page_count
        pd.metadata = {k: (v or "") for k, v in (doc.metadata or {}).items()}
        pd.encryption = pd.metadata.get("encryption", "") or ""
        pd.xmp = doc.get_xml_metadata() or ""
        pd.object_count = doc.xref_length()
        for i, page in enumerate(doc):
            pd.page_sizes.append((round(page.rect.width), round(page.rect.height)))
            pd.words.append(_words_with_fonts(page, i))
            pd.white_boxes.append(_white_boxes(page))
            fonts = page.get_fonts()
            pd.fonts.append({_strip_subset(f[3]) for f in fonts})
            pd.font_objects.append([(f[0], _strip_subset(f[3])) for f in fonts])
            pd.streams.append(len(page.get_contents()))
    return pd


def rows(words: list[Word], tol: float = 2.5) -> list[list[Word]]:
    """Group a page's words into visual lines by vertical position, left to right."""
    out: list[list[Word]] = []
    for w in sorted(words, key=lambda w: (w.yc, w.bbox[0])):
        if out and abs(out[-1][0].yc - w.yc) <= tol:
            out[-1].append(w)
        else:
            out.append([w])
    return [sorted(r, key=lambda w: w.bbox[0]) for r in out]
