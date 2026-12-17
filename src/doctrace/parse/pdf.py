"""Open a PDF once and collect everything the checks need.

Nothing here judges the document; it only records facts: words with their font
and position, white boxes drawn on the page, file structure and metadata.
"""

from __future__ import annotations

import hashlib
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path

import pymupdf

log = logging.getLogger(__name__)
TEXT_ONLY = pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_IMAGES

Rect = tuple[float, float, float, float]
# A small file can unpack into something enormous. No honest statement comes near these limits.
MAX_PAGES = 500
MAX_PAGE_WORDS = 10_000
MAX_PICTURE = 120_000_000  # pixels; phone cameras stop at about 108 million
TOO_LARGE = "too large to read safely"
FEW_WORDS = 12  # a page-sized picture with less text than this is a scan with a footer


class TooLarge(Exception):
    """The file would take too much memory or time to read."""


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
    unread_pages: set[int] = field(default_factory=set)  # damaged, or only a picture
    sha256: str = ""  # of the file as it was sent; a photo's `data` is a PDF made from it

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
    """Where each saved version of the file ends."""
    # A file arranged for fast web viewing carries a %%EOF near its start too. Its header gives
    # the length of the first full version (/L), so a marker before that isn't a version.
    head = data[:1024]
    length = re.search(rb"/L\s+(\d+)", head) if b"/Linearized" in head else None
    first_end = min(int(length.group(1)), len(data)) if length else 0
    offsets = []
    for m in re.finditer(rb"%%EOF", data):
        end = m.end()
        while end < len(data) and data[end : end + 1] in (b"\r", b"\n"):
            end += 1
        if end >= first_end - 8:  # the length may or may not count the last line break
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
    found = page.get_text("words", sort=False)
    if len(found) > MAX_PAGE_WORDS:
        raise TooLarge
    spans = []
    for block in page.get_text("dict", flags=TEXT_ONLY)["blocks"]:
        for line in block.get("lines", []):
            for span in line["spans"]:
                spans.append((*span["bbox"], _strip_subset(span["font"]), span["size"]))
    out = []
    for i, w in enumerate(found):
        x, y = (w[0] + w[2]) / 2, (w[1] + w[3]) / 2
        font, size = "", 0.0
        for x0, y0, x1, y1, sfont, ssize in spans:
            if x0 <= x < x1 and y0 <= y < y1:
                font, size = sfont, ssize  # last match wins: spans drawn later sit on top
        out.append(Word(w[4], page_no, tuple(w[:4]), font, round(size, 2), i))
    return out


def _has_big_picture(page: pymupdf.Page, share: float = 0.3) -> bool:
    area = abs(page.rect)
    return any(abs(pymupdf.Rect(im["bbox"]) & page.rect) > share * area
               for im in page.get_image_info())


def _is_picture(page: pymupdf.Page, words: list[Word]) -> bool:
    """Is this page a scan, whatever text the file also holds? Scanner programs add an
    invisible text layer (their own reading, with its own mistakes) or a line of small print.
    Neither is what the reviewer sees, so such a page is read again from the picture."""
    if not words or not page.get_images() or not _has_big_picture(page, 0.7):
        return False
    if len(words) < FEW_WORDS:
        return True
    letters = [(len(s["chars"]), s["type"] == 3) for s in page.get_texttrace()]  # 3 = invisible
    return sum(n for n, hidden in letters if hidden) > 0.9 * sum(n for n, _ in letters)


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


def _photo_to_pdf(data: bytes) -> bytes:
    """Put a photo on a page of ordinary size. One point per pixel would make a phone photo
    metres wide, far too large to read with limits meant for A4."""
    mu = pymupdf.mupdf  # reads the header only, so an enormous picture costs nothing
    size = mu.fz_new_image_from_buffer(mu.fz_new_buffer_from_copied_data(data))
    w, h = size.w(), size.h()
    if w * h > MAX_PICTURE:
        raise TooLarge
    long, short = (842, 595) if w > h else (595, 842)
    scale = min(long / w, short / h)
    with pymupdf.open() as doc:
        page = doc.new_page(width=max(1, w * scale), height=max(1, h * scale))
        page.insert_image(page.rect, stream=data)
        return doc.tobytes()


def parse_pdf(
    source: str | Path | bytes, passwords: tuple[str, ...] | list[str] = (), name: str = ""
) -> ParsedDoc:
    """Parse a PDF from a path or bytes. Never raises; check `.ok` and `.error`."""
    if isinstance(source, (str, Path)):
        data = Path(source).read_bytes()
        name = name or Path(source).name
    else:
        data = source
    sent = hashlib.sha256(data).hexdigest()
    if data[:3] == b"\xff\xd8\xff" or data[:8] == b"\x89PNG\r\n\x1a\n":  # a photo or screenshot
        try:
            data = _photo_to_pdf(data)
        except Exception as exc:  # noqa: BLE001 - not a usable picture
            log.info("cannot read image: %s", type(exc).__name__)
            why = TOO_LARGE if isinstance(exc, TooLarge) else "cannot open the picture"
            return ParsedDoc(name or "upload", data, ok=False, error=why, sha256=sent)
    pd = ParsedDoc(name=name or "upload.pdf", data=data, sha256=sent)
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
        if doc.page_count > MAX_PAGES:
            pd.ok, pd.error = False, TOO_LARGE
            return pd
        pd.metadata = {k: (v or "") for k, v in (doc.metadata or {}).items()}
        pd.encryption = pd.metadata.get("encryption", "") or ""
        pd.object_count = doc.xref_length()
        try:
            pd.xmp = doc.get_xml_metadata() or ""
        except Exception as exc:  # noqa: BLE001 - a damaged block counts as none
            log.info("cannot read XMP: %s", type(exc).__name__)
        for i in range(doc.page_count):
            try:
                facts = _page_facts(doc[i], i)
            except TooLarge:
                log.info("page %d is too large to read safely", i + 1)
                pd.ok, pd.error = False, TOO_LARGE
                return pd
            except Exception as exc:  # noqa: BLE001 - a damaged page is kept as an empty one
                log.info("cannot read page %d: %s", i + 1, type(exc).__name__)
                facts = ((595, 842), [], [], [], 0, True)
            size, words, boxes, fonts, streams, unread = facts
            if unread:
                pd.unread_pages.add(i)
            pd.page_sizes.append(size)
            pd.words.append(words)
            pd.white_boxes.append(boxes)
            pd.fonts.append({name for _, name in fonts})
            pd.font_objects.append(fonts)
            pd.streams.append(streams)
    return pd


def _page_facts(page: pymupdf.Page, i: int) -> tuple:
    """Size, words, white boxes, fonts and number of content streams of one page, and whether
    it shows something we can't read."""
    if sum(im[2] * im[3] for im in page.get_images()) > MAX_PICTURE:
        raise TooLarge
    words = _words_with_fonts(page, i)
    if _is_picture(page, words):
        words = []
    return ((round(page.rect.width), round(page.rect.height)), words, _white_boxes(page),
            [(f[0], _strip_subset(f[3])) for f in page.get_fonts()], len(page.get_contents()),
            not words and _has_big_picture(page))


def rows(words: list[Word], tol: float = 2.5) -> list[list[Word]]:
    """Group a page's words into visual lines by vertical position, left to right."""
    out: list[list[Word]] = []
    for w in sorted(words, key=lambda w: (w.yc, w.bbox[0])):
        if out and abs(out[-1][0].yc - w.yc) <= tol:
            out[-1].append(w)
        else:
            out.append([w])
    return [sorted(r, key=lambda w: w.bbox[0]) for r in out]
