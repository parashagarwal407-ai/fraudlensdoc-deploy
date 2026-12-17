"""Read scanned statements: turn page images into positioned words, fully offline.

Uses RapidOCR (PaddleOCR models bundled in the package, run with ONNX Runtime). If it isn't
installed, scans are reported as not checked, exactly as before.
"""

from __future__ import annotations

import logging
import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from itertools import product

import numpy as np
import pymupdf

from doctrace.money import parse_amount
from doctrace.parse.pdf import ParsedDoc, Rect, Word, open_pdf
from doctrace.parse.statement import Statement

log = logging.getLogger(__name__)
DPI = 150
MAX_PAGES = 12
MAX_REPAIRS = 12  # more doubtful rows than this means the scan is too poor to judge
_BROKEN_AMOUNT = re.compile(r"^[\d,.]+[.,]\d{2}$")


@lru_cache(maxsize=1)
def engine():
    try:
        from rapidocr_onnxruntime import RapidOCR
    except ImportError:
        log.info("OCR not installed: scanned pages can't be read")
        return None
    return RapidOCR()


def page_image(page: pymupdf.Page, dpi: int = DPI, clip: Rect | None = None) -> np.ndarray:
    pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csRGB, alpha=False,
                          clip=pymupdf.Rect(clip) if clip else None)
    return np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, 3)


def tidy(token: str) -> str:
    """Repair separators OCR confuses in amounts: 1.23.456,00 -> 1,23,456.00."""
    if _BROKEN_AMOUNT.match(token) and parse_amount(token) is None:
        whole = re.sub(r"[.,]", "", token[:-3])
        fixed = f"{whole}.{token[-2:]}"
        return fixed if parse_amount(fixed) is not None else token
    return token


# OCR drops spaces: 02Jun2026 -> 02-Jun-2026, 01/06/2026to31/08/2026 -> two dates
_JOINED = [(re.compile(r"\b(\d{1,2})([A-Z][a-z]{2})(\d{4})"), r"\1-\2-\3"),
           (re.compile(r"(\d{4})to(\d)"), r"\1 to \2"),
           (re.compile(r"(Period|Balance|Pay|Earnings|Deductions)\s*:\s*(?=\S)"), r"\1 : "),
           (re.compile(r"(?<=IFSC)\s*[:;]\s*([A-Z]{4})O"), r" : \g<1>0")]


def _words(result, page_no: int, scale: float) -> list[Word]:
    out: list[Word] = []
    for quad, text, _conf in result or []:
        for pattern, fix in _JOINED:
            text = pattern.sub(fix, text)
        xs, ys = [q[0] for q in quad], [q[1] for q in quad]
        x0, x1, y0, y1 = min(xs) * scale, max(xs) * scale, min(ys) * scale, max(ys) * scale
        unit = (x1 - x0) / max(1, len(text))
        for m in re.finditer(r"\S+", text):
            box = (x0 + m.start() * unit, y0, x0 + m.end() * unit, y1)
            out.append(Word(tidy(m.group()), page_no, box, "ocr", 0.0, len(out)))
    return out


def _level(words: list[Word]) -> float:
    """Undo a small page tilt so that a table row sits on one line again. Returns the slope."""
    pairs = []
    for a in words:
        right = [b for b in words if b.bbox[0] > a.bbox[2] + 60 and abs(b.yc - a.yc) < 7]
        if right:
            b = min(right, key=lambda b: abs(b.yc - a.yc))
            pairs.append((b.yc - a.yc) / (b.xc - a.xc))
    slope = float(np.median(pairs)) if len(pairs) >= 10 else 0.0
    if abs(slope) < 0.0005:
        return 0.0
    for w in words:
        d = slope * w.xc
        w.bbox = (w.bbox[0], w.bbox[1] - d, w.bbox[2], w.bbox[3] - d)
    return slope


def read_scan(pd: ParsedDoc) -> bool:
    """Fill in the words of a PDF that has no text. Returns False if nothing could be read."""
    ocr = engine()
    if ocr is None:
        return False
    doc, _, _ = open_pdf(pd.data, [pd.password_used] if pd.password_used else [])
    if doc is None:
        return False
    with doc:
        images = [page_image(page) for page in list(doc)[:MAX_PAGES]]
    with ThreadPoolExecutor(max_workers=3) as pool:
        for i, (result, _) in enumerate(pool.map(lambda im: ocr(im, use_cls=False), images)):
            pd.words[i] = _words(result, i, 72 / DPI)
            pd.tilt[i] = _level(pd.words[i])
    pd.ocr = pd.has_text
    return pd.ocr


def _reread(page: pymupdf.Page, box: Rect) -> list[float]:
    """Other ways the same printed number can be read, at higher zoom."""
    ocr, out = engine(), []
    clip = (box[0] - 4, box[1] - 2.5, box[2] + 4, box[3] + 2.5)
    for dpi in (250, 320, 400):
        result, _ = ocr(page_image(page, dpi, clip), use_det=False, use_cls=False)
        for text, _conf in result or []:
            value = parse_amount(tidy(text.replace(" ", "")))
            if value is not None:
                out.append(value)
    return out


def _agreed(values: list[float]) -> float:
    """The most common reading; the first one wins a tie."""
    return Counter(values).most_common(1)[0][0]


def _mark_gaps(st: Statement) -> None:
    """A row OCR missed leaves a hole in the line spacing. The sum across a hole can't be
    judged, and neither can the first row of a page (the row above it is on another page)."""
    steps = [b.row_bbox[1] - a.row_bbox[1] for a, b in zip(st.txns, st.txns[1:], strict=False)
             if a.page == b.page]
    usual = float(np.median(np.abs(steps))) if steps else 0.0
    for a, b in zip(st.txns, st.txns[1:], strict=False):
        b.gap_before = (a.page != b.page
                        or abs(b.row_bbox[1] - a.row_bbox[1]) > 1.6 * max(usual, 1.0))


def repair(pd: ParsedDoc, st: Statement) -> int:
    """Re-read the numbers around every sum that doesn't add up.

    OCR can misread a digit, and that must never become an accusation. If any re-reading of
    the printed numbers makes the sum work, it was OCR noise. An edited amount is printed
    clearly, reads the same every time, and stays broken. Returns the rows repaired.
    """
    doc, _, _ = open_pdf(pd.data, [pd.password_used] if pd.password_used else [])
    if doc is None:
        return 0
    fixed = tried = 0
    broken = []
    with doc:
        running = st.opening_balance
        for i, t in enumerate(st.txns):
            prev = running
            if t.balance is not None:
                running = t.balance
            elif running is not None:
                running = round(running - (t.debit or 0) + (t.credit or 0), 2)
            side = "credit" if t.credit is not None else "debit"
            amount = getattr(t, side)
            if prev is None or amount is None or t.balance is None or not t.amount_bbox:
                continue
            sign = 1 if side == "credit" else -1
            if abs(prev + sign * amount - t.balance) <= 0.011:
                continue
            tried += 1
            if tried > MAX_REPAIRS:
                break
            page = doc[t.page]
            amounts = [amount, *_reread(page, pd.printed(t.page, t.amount_bbox))]
            balances = [t.balance, *_reread(page, pd.printed(t.page, t.balance_bbox))]
            last = st.txns[i - 1] if i else None
            before = [prev, *(_reread(doc[last.page], pd.printed(last.page, last.balance_bbox))
                              if last and last.balance is not None and last.balance_bbox
                              else ())]
            for p, a, b in product(before, amounts, balances):
                if abs(p + sign * a - b) <= 0.011:
                    setattr(t, side, a)
                    t.balance = running = b
                    if last and last.balance is not None:
                        last.balance = p
                    fixed += 1
                    break
            else:
                broken.append(t)
                # still wrong: report the value most zooms agree on, not a one-off misreading
                setattr(t, side, _agreed(amounts))
                t.balance = running = _agreed(balances)
    if broken:
        _mark_gaps(st)
    return fixed
