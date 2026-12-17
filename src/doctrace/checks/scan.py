"""Scanned pages: numbers pasted onto a scan lack the paper's own noise.

A scanner or phone camera adds fine grain to the whole page, including the white around the
text. A number typed or pasted on afterwards sits on a perfectly flat patch. Each amount's
background is compared with the other amounts on the same page.
"""

from __future__ import annotations

import numpy as np

from doctrace.finding import Finding
from doctrace.parse.ocr import page_image, scan_dpi
from doctrace.parse.pdf import ParsedDoc, open_pdf
from doctrace.parse.statement import Statement

# Grey levels, measured on blank paper. Around the digits, picture compression makes its own
# noise, which comes and goes by chance; blank paper without grain means compression or a
# computer drawing smoothed it, and such a page can't show a patch.
MIN_GRAIN = 0.8
FLAT = 0.35  # a patch has less than this share of the page's usual grain


def _grain(img: np.ndarray, box, scale: float) -> float | None:
    x0, y0, x1, y1 = (int(v * scale) for v in (box[0], box[1], box[2], box[3]))
    crop = img[max(0, y0) : y1, max(0, x0) : x1].astype(float)
    if crop.size < 60:
        return None
    paper = crop > np.percentile(crop, 60) - 12  # leave out the ink
    flat = np.abs(np.diff(crop, axis=1))[paper[:, 1:] & paper[:, :-1]]
    return float(np.mean(flat)) if flat.size > 30 else None


def _blank_beside(box, words) -> tuple[float, float, float, float] | None:
    """An empty piece of paper of the same size, just left of a number."""
    x1 = box[0] - 6
    strip = (x1 - (box[2] - box[0]), box[1], x1, box[3])
    hit = any(w.bbox[0] < x1 and strip[0] < w.bbox[2] and w.bbox[1] < strip[3]
              and strip[1] < w.bbox[3] for w in words)
    return None if hit or strip[0] < 0 else strip


def unverifiable(pd: ParsedDoc, st: Statement) -> list[Finding]:
    """A scan never gets a clean pass: printing and scanning erases every trace of the file's
    origin, so the arithmetic can look right while nothing proves who made it."""
    if not st.readable:
        return [Finding("integrity.scan_unread", "integrity", 0.4,
                        "This is a scan and its transaction table couldn't be read, so the sums "
                        "weren't checked. Ask for the bank's original PDF or an Account "
                        "Aggregator copy.")]
    return [Finding("integrity.scan_origin", "integrity", 0.3,
                    "This is a scan or photo. The sums were checked by reading the image, but a "
                    "scan can't show which software made the document. Ask for the bank's "
                    "original PDF or an Account Aggregator copy.")]


def payslip(found: list[Finding]) -> list[Finding]:
    """A scanned payslip: a misread digit breaks a sum just as an edit does, and the numbers
    aren't read again as they are for statements, so a broken sum is only a question."""
    says = (f" As read, the numbers don't fit: {found[0].message} A misread digit can cause this, "
            "so compare it with the page." if found else "")
    return [Finding("integrity.scan_payslip", "integrity", 0.4 if found else 0.3,
                    f"This is a scan or photo of a payslip, which can't show who made it.{says} "
                    "Ask for the employer's original PDF.",
                    found[0].page if found else None, found[0].bbox if found else None)]


def patches(pd: ParsedDoc, st: Statement) -> list[Finding]:
    doc, _, _ = open_pdf(pd.data, [pd.password_used] if pd.password_used else [])
    if doc is None:
        return []
    out = []
    with doc:
        for p in range(min(len(doc), len(pd.words))):
            cells = [(w, w.bbox) for t in st.txns if t.page == p
                     for w in [*t.amount_words, t.balance_word] if w is not None]
            if len(cells) < 8:
                continue
            dpi = scan_dpi(doc[p])
            img = page_image(doc[p], dpi)[:, :, 1]
            grain = [(w, g) for w, b in cells
                     if (g := _grain(img, pd.printed(p, b), dpi / 72)) is not None]
            usual = float(np.median([g for _, g in grain])) if grain else 0.0
            paper = [g for _, b in cells if (s := _blank_beside(b, pd.words[p]))
                     and (g := _grain(img, pd.printed(p, s), dpi / 72)) is not None]
            odd = [(w, g) for w, g in grain if g < FLAT * usual]
            if not paper or float(np.median(paper)) < MIN_GRAIN or not odd \
                    or len(odd) > len(grain) // 3:
                continue
            w = min(odd, key=lambda x: x[0].yc)[0]
            out.append(Finding(
                "integrity.scan_patch", "integrity", 0.8,
                f"On page {p + 1}, the background behind '{w.text}' is perfectly clean while the "
                f"rest of the scan has paper grain ({len(odd)} such number(s)). This is how a "
                "number pasted onto a scan looks.", p, w.bbox,
                {"value": w.text, "count": len(odd)}))
    return out[:3]
