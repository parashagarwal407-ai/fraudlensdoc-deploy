"""Scanned pages: numbers pasted onto a scan lack the paper's own noise.

A scanner or phone camera adds fine grain to the whole page, including the white around the
text. A number typed or pasted on afterwards sits on a perfectly flat patch. Each amount's
background is compared with the other amounts on the same page.
"""

from __future__ import annotations

import numpy as np

from doctrace.finding import Finding
from doctrace.parse.ocr import DPI, page_image
from doctrace.parse.pdf import ParsedDoc, open_pdf
from doctrace.parse.statement import Statement

MIN_GRAIN = 0.8  # grey levels; a page without grain can't show a patch
FLAT = 0.35  # a patch has less than this share of the page's usual grain


def _grain(img: np.ndarray, box, scale: float) -> float | None:
    x0, y0, x1, y1 = (int(v * scale) for v in (box[0], box[1], box[2], box[3]))
    crop = img[max(0, y0) : y1, max(0, x0) : x1].astype(float)
    if crop.size < 60:
        return None
    paper = crop > np.percentile(crop, 60) - 12  # leave out the ink
    flat = np.abs(np.diff(crop, axis=1))[paper[:, 1:] & paper[:, :-1]]
    return float(np.mean(flat)) if flat.size > 30 else None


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
            img = page_image(doc[p])[:, :, 1]
            grain = [(w, g) for w, b in cells
                     if (g := _grain(img, pd.printed(p, b), DPI / 72)) is not None]
            usual = float(np.median([g for _, g in grain])) if grain else 0.0
            odd = [(w, g) for w, g in grain if g < FLAT * usual]
            if usual < MIN_GRAIN or not odd or len(odd) > len(grain) // 3:
                continue
            w = min(odd, key=lambda x: x[0].yc)[0]
            out.append(Finding(
                "integrity.scan_patch", "integrity", 0.8,
                f"On page {p + 1}, the background behind '{w.text}' is perfectly clean while the "
                f"rest of the scan has paper grain ({len(odd)} such number(s)). This is how a "
                "number pasted onto a scan looks.", p, w.bbox,
                {"value": w.text, "count": len(odd)}))
    return out[:3]
