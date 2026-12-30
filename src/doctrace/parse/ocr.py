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
from doctrace.parse.statement import Statement, Txn

log = logging.getLogger(__name__)
DPI = 150
MAX_PIXELS = 5000  # along the longer side; A4 at 150 dpi is 1,754
MAX_PAGES = 12
COLUMN_SPACE = 5.0  # points; words closer than this may be pieces of one number
MAX_REPAIRS = 12  # more doubtful rows than this means the scan is too poor to judge
WIDE_MARKS = str.maketrans("，．", ",.")  # the reader also knows Chinese punctuation
_DOTTED = re.compile(r"^-?\d{1,3}([.,]\d{2,3})*[.,]\d{3}$")
_BROKEN_AMOUNT = re.compile(r"^[\d,.]+[.,]\d{2}$")


@lru_cache(maxsize=1)
def engine():
    try:
        from rapidocr_onnxruntime import RapidOCR
    except ImportError:
        log.info("OCR not installed: scanned pages can't be read")
        return None
    return RapidOCR()


def scan_dpi(page: pymupdf.Page) -> int:
    """Pages larger than a sheet of paper are read at a lower zoom, so they fit in memory."""
    return max(1, min(DPI, int(72 * MAX_PIXELS / max(1, page.rect.width, page.rect.height))))


def page_image(page: pymupdf.Page, dpi: int = DPI, clip: Rect | None = None) -> np.ndarray:
    pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csRGB, alpha=False,
                          clip=pymupdf.Rect(clip) if clip else None)
    return np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, 3)


def tidy(token: str) -> str:
    """Repair separators OCR confuses in amounts: 1.23.456,00 -> 1,23,456.00."""
    token = token.translate(WIDE_MARKS)
    if _BROKEN_AMOUNT.match(token) and parse_amount(token) is None:
        whole = re.sub(r"[.,]", "", token[:-3])
        fixed = f"{whole}.{token[-2:]}"
        return fixed if parse_amount(fixed) is not None else token
    return token


# OCR drops spaces: 02Jun2026 -> 02-Jun-2026, 01/06/2026to31/08/2026 -> two dates
# In small print it also adds spaces inside numbers (51, 419.00 -> 51,419.00, which would
# otherwise be read as 419.00) and drops the dashes of a date (17082026 -> 17-08-2026).
_JOINED = [(re.compile(r"(?<=\d)\s*([.,])\s*(?=\d)"), r"\1"),
           (re.compile(r"^(0[1-9]|[12]\d|3[01])[-/]?(0[1-9]|1[0-2])[-/]?(20\d{2})(?!\d)"),
            r"\1-\2-\3"),
           (re.compile(r"\b(\d{1,2})([A-Z][a-z]{2})(\d{4})"), r"\1-\2-\3"),
           (re.compile(r"(\d{4})to(\d)"), r"\1 to \2"),
           (re.compile(r"(Period|Balance|Pay|Earnings|Deductions)\s*:\s*(?=\S)"), r"\1 : "),
           (re.compile(r"(?<=IFSC)\s*[:;]\s*([A-Z]{4})O"), r" : \g<1>0")]


def _words(result, page_no: int, scale: float) -> list[Word]:
    out: list[Word] = []
    for quad, text, _conf in result or []:
        text = text.translate(WIDE_MARKS)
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
        pages = [doc[i] for i in range(min(len(doc), MAX_PAGES))]
        zooms = [scan_dpi(page) for page in pages]
        images = [page_image(page, dpi) for page, dpi in zip(pages, zooms, strict=True)]
    with ThreadPoolExecutor(max_workers=3) as pool:
        for i, (result, _) in enumerate(pool.map(lambda im: ocr(im, use_cls=False), images)):
            pd.words[i] = _words(result, i, 72 / zooms[i])
            pd.tilt[i] = _level(pd.words[i])
    pd.ocr = pd.has_text
    pd.unread_pages = {i for i, words in enumerate(pd.words) if not words}
    return pd.ocr


def _reread(pd: ParsedDoc, page: pymupdf.Page, box: Rect) -> list[float]:
    """Other ways the same printed number can be read, at higher zoom.

    The reader sometimes misses the front of a number (419.00 for 51,419.00), so the blank
    space to its left is read again too, up to the next column."""
    ocr, out = engine(), []
    lefts = [w.bbox[2] + 2 for w in pd.words[page.number]
             if abs(w.yc - (box[1] + box[3]) / 2) < 4 and w.bbox[2] < box[0] - COLUMN_SPACE]
    left = min(box[0] - 4, max([box[0] - 40, *lefts]))
    box = pd.printed(page.number, box)
    clip = (left, box[1] - 2.5, box[2] + 4, box[3] + 2.5)
    for dpi in (250, 320, 400):
        result, _ = ocr(page_image(page, dpi, clip), use_det=False, use_cls=False)
        for text, _conf in result or []:
            # blank space can read as a currency sign, and a thousands comma as a point
            text = re.sub(r"^[^\d-]+", "", text.replace(" ", ""))
            if _DOTTED.match(text):
                text = text.replace(".", ",")
            value = parse_amount(tidy(text), whole=True)
            if value is not None:
                out.append(value)
    return out


def _steady(values: list[float]) -> bool:
    """Did the new readings confirm the first one? One odd reading is allowed if two agree."""
    same = values.count(values[0]) - 1
    return same >= 2 or (same == 1 and len(values) == 2)


def _slip(shown: float, right: float) -> str:
    """Would a reading mistake turn the number that makes the sum work into the one read?
    'digit': one digit was taken for another. 'lost': digits are missing (11.00 for 1,011.00).
    '': no, so someone changed it."""
    a, b = (f"{abs(x):.2f}".replace(".", "") for x in (shown, right))
    if len(a) == len(b):
        return "digit" if sum(x != y for x, y in zip(a, b, strict=True)) == 1 else ""
    rest = iter(b)
    return "lost" if len(a) < len(b) and all(x in rest for x in a) else ""


def _digits_wide(text: str) -> float:
    """The room a number takes up in print, counted in digits."""
    return sum(0.5 if c in ",." else c.isdigit() for c in text)


def _roomy(st: Statement) -> set[Rect]:
    """Numbers printed with room for at least one more digit than was read: a digit was lost,
    or the number is in another font."""
    cells = [w for t in st.txns for w in [*t.amount_words, t.balance_word] if w]
    room = [((w.bbox[2] - w.bbox[0]) / _digits_wide(w.text), w) for w in cells]
    usual = float(np.median([r for r, _ in room])) if room else 1.0
    return {w.bbox for r, w in room if (r / usual - 1) * _digits_wide(w.text) > 1}


def _check_closing(pd: ParsedDoc, st: Statement, doc) -> None:
    """Keep the closing balance only if it was read reliably and sits right below the last row
    read. Otherwise rows may be missing between them, and a difference proves nothing."""
    last = st.txns[-1] if st.txns else None
    if st.closing_balance is None or not last or last.balance is None or not last.balance_bbox:
        st.closing_balance = None
    elif abs(st.closing_balance - last.balance) > 0.011:
        near = last.page == st.closing_page and abs(
            _middle(st.closing_bbox) - _height(last)) <= 1.6 * _line_step(st)
        if not near or not _steady(
                [st.closing_balance, *_reread(pd, doc[st.closing_page], st.closing_bbox)]) \
                or not _steady([last.balance, *_reread(pd, doc[last.page], last.balance_bbox)]):
            st.closing_balance = None


def _agreed(values: list[float]) -> float:
    """The most common reading; the first one wins a tie."""
    return Counter(values).most_common(1)[0][0]


def _middle(box: Rect) -> float:
    return (box[1] + box[3]) / 2


def _height(t: Txn) -> float:
    """Where a row sits on the page. The middle of one number is steadier than the edge of the
    whole row, which moves with the tallest box the reader drew."""
    return _middle(t.balance_bbox or t.row_bbox)


def _line_step(st: Statement) -> float:
    """The usual distance between rows. Missed rows only make steps longer, so take a short one:
    the middle one is already two rows when every other row was missed."""
    steps = [abs(_height(b) - _height(a)) for a, b in zip(st.txns, st.txns[1:], strict=False)
             if a.page == b.page]
    return float(np.percentile(steps, 25)) if steps else 0.0


def _mark_gaps(st: Statement) -> None:
    """A row OCR missed leaves a hole in the line spacing. The sum across a hole can't be
    judged, and neither can the first row of a page (the row above it is on another page)."""
    usual = _line_step(st)
    if st.txns and st.opening_bbox:  # rows missed between the opening balance and the first
        t = st.txns[0]
        t.gap_before = (t.page != st.opening_page
                        or abs(_height(t) - _middle(st.opening_bbox)) > 1.6 * max(usual, 1.0))
    for a, b in zip(st.txns, st.txns[1:], strict=False):
        upper = min(a, b, key=lambda t: t.row_bbox[1])  # its description may fill the space
        b.gap_before = (b.gap_before or a.page != b.page or not upper.wrapped
                        and abs(_height(b) - _height(a)) > 1.6 * max(usual, 1.0))


def repair(pd: ParsedDoc, st: Statement) -> int:
    """Re-read the numbers around every sum that doesn't add up.

    OCR can misread a digit, and that must never become an accusation. If any re-reading of
    the printed numbers makes the sum work, it was OCR noise. An edited amount is printed
    clearly, reads the same every time, and stays broken. A sum that stays broken while its
    numbers read differently each time can't be judged. Neither can one explained by:
      - lost digits with empty room for them;
      - one wrong digit in a balance, when the rows above and below agree on the right one;
      - any other slip, on a scan where more numbers were misread or rows were missed.
    Returns the rows repaired.
    """
    doc, _, _ = open_pdf(pd.data, [pd.password_used] if pd.password_used else [])
    if doc is None:
        return 0
    fixed = tried = 0
    roomy, doubtful = _roomy(st), set()  # doubtful: boxes of numbers that were read badly
    broken, unsure, slips = [], [], []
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
                for x in st.txns:
                    x.gap_before = True  # too poor to judge any row
                break
            page = doc[t.page]
            amounts = [amount, *_reread(pd, page, t.amount_bbox)]
            balances = [t.balance, *_reread(pd, page, t.balance_bbox)]
            last = st.txns[i - 1] if i else None
            above = ((last.page, last.balance_bbox) if last and last.balance is not None
                     else (st.opening_page, st.opening_bbox) if not last else (0, None))
            before = [prev, *(_reread(pd, doc[above[0]], above[1]) if above[1] else ())]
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
                # a number in doubt here is still in doubt as the next row's previous balance
                boxes = (t.amount_bbox, t.balance_bbox, above[1])
                doubtful.update(b for b, v in zip(boxes, (amounts, balances, before), strict=True)
                                if not _steady(v))
                change = sign * getattr(t, side)
                why = [_slip(change, t.balance - prev), _slip(t.balance, prev + change),
                       _slip(prev, t.balance - change)]
                lost = any(w == "lost" and b in roomy for w, b in zip(why, boxes, strict=True))
                if lost or doubtful & set(boxes):
                    unsure.append(t)
                elif any(why):
                    if slips and slips[-1][0] is last and slips[-1][1] == round(
                            t.balance - change, 2):
                        unsure += [last, t]
                    slips.append((t, round(prev + change, 2)))
        _check_closing(pd, st, doc)
    if broken:
        _mark_gaps(st)
    missed = any(b.gap_before and a.page == b.page
                 for a, b in zip(st.txns, st.txns[1:], strict=False))
    for t in unsure + ([t for t, _ in slips] if fixed or doubtful or missed else []):
        t.gap_before = True
    return fixed
