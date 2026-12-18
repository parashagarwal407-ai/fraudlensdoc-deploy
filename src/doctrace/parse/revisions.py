"""Recover earlier versions of a PDF that was saved incrementally.

Many editors append changes to the end of the file instead of rewriting it, so
the bytes up to each earlier %%EOF are still a complete, older PDF. Comparing
the words of each older version with the final one shows exactly what changed.
"""

from __future__ import annotations

import logging
from collections import Counter
from dataclasses import dataclass, field

import pymupdf

from doctrace.money import parse_amount
from doctrace.parse.pdf import ParsedDoc, Rect, Word, open_pdf

log = logging.getLogger(__name__)


@dataclass
class Change:
    page: int
    old: str | None
    new: str | None
    bbox: Rect


@dataclass
class Revision:
    index: int  # 0 = first version
    end_offset: int
    opened: bool
    producer: str = ""
    changes: list[Change] = field(default_factory=list)


def _words(doc) -> list[list[Word]]:
    pages = []
    for i, page in enumerate(doc):
        pages.append(
            [Word(w[4], i, tuple(w[:4]), order=n) for n, w in enumerate(page.get_text("words"))]
        )
    return pages


def _key(w: Word) -> tuple:
    return (w.text, round(w.bbox[0]), round(w.bbox[1]))


def _shared(a: Rect, b: Rect) -> float:
    """The area two boxes share. Tightly spaced lines touch, so the largest overlap is the
    word that was replaced."""
    return (max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
            * max(0.0, min(a[3], b[3]) - max(a[1], b[1])))


def diff_pages(before: list[list[Word]], after: list[list[Word]]) -> list[Change]:
    """Words added or removed between two versions, paired by position where possible."""
    changes: list[Change] = []
    for p in range(max(len(before), len(after))):
        old = before[p] if p < len(before) else []
        new = after[p] if p < len(after) else []
        old_c, new_c = Counter(map(_key, old)), Counter(map(_key, new))
        removed = [w for w in old if (old_c - new_c)[_key(w)] > 0]
        added = [w for w in new if (new_c - old_c)[_key(w)] > 0]
        used: set[int] = set()
        for a in added:
            match = max((i for i in range(len(removed)) if i not in used),
                        key=lambda i: _shared(a.bbox, removed[i].bbox), default=None)
            if match is None or not _shared(a.bbox, removed[match].bbox):
                # overlay edit: the old word is still there, hidden under a box
                under = max(old, key=lambda w: _shared(a.bbox, w.bbox), default=None)
                under = under if under and _shared(a.bbox, under.bbox) else None
                changes.append(Change(p, under.text if under else None, a.text, a.bbox))
            else:
                used.add(match)
                changes.append(Change(p, removed[match].text, a.text, a.bbox))
        for i, r in enumerate(removed):
            if i not in used:
                changes.append(Change(p, r.text, None, r.bbox))
    return changes


def _signature_boxes(doc) -> list[list[pymupdf.Rect]]:
    return [[w.rect for w in page.widgets(types=[pymupdf.PDF_WIDGET_TYPE_SIGNATURE])]
            for page in doc]


def _is_signature(c: Change, boxes: list[list[pymupdf.Rect]]) -> bool:
    """A bank that signs its PDFs adds 'Digitally signed by ...' in a second save. That isn't
    an edit, unless the signature covers an amount."""
    centre = pymupdf.Point((c.bbox[0] + c.bbox[2]) / 2, (c.bbox[1] + c.bbox[3]) / 2)
    return c.page < len(boxes) and any(centre in r for r in boxes[c.page]) \
        and (c.old is None or parse_amount(c.old) is None)


def recover(pd: ParsedDoc) -> list[Revision]:
    """Every earlier version, with the words that differ from the final file."""
    if len(pd.eof_offsets) < 2 or not pd.ok:
        return []
    final_doc, _, _ = open_pdf(pd.data, [pd.password_used] if pd.password_used else [])
    if final_doc is None:
        return []
    with final_doc:
        damaged = final_doc.is_repaired
        try:
            final_words, signed = _words(final_doc), _signature_boxes(final_doc)
        except Exception as exc:  # noqa: BLE001 - a damaged page: nothing to compare
            log.info("cannot compare versions: %s", type(exc).__name__)
            return []
    out = []
    for i, end in enumerate(pd.eof_offsets[:-1]):
        doc, _, _ = open_pdf(pd.data[:end], [pd.password_used] if pd.password_used else [])
        if doc is None:
            out.append(Revision(i, end, opened=False))
            continue
        with doc:
            rev = Revision(i, end, opened=True, producer=(doc.metadata or {}).get("producer", ""))
            try:
                before = _words(doc)
            except Exception as exc:  # noqa: BLE001 - a damaged page
                log.info("cannot read version %d: %s", i, type(exc).__name__)
                before = None
            # a real earlier version is a complete file; one that had to be repaired to open
            # (while the whole file didn't) is only a fragment, so it proves nothing
            if before is None or (doc.is_repaired and not damaged):
                rev.opened = False
            else:
                rev.changes = [c for c in diff_pages(before, final_words)
                               if not _is_signature(c, signed)]
        out.append(rev)
    return out
