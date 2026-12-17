"""File-structure checks: hidden earlier versions, editor traces, dates, extra fonts,
and text hidden under white boxes."""

from __future__ import annotations

import re
from collections import Counter
from datetime import datetime, timedelta, timezone

from doctrace.finding import Finding
from doctrace.money import parse_amount
from doctrace.parse.pdf import ParsedDoc, Word
from doctrace.parse.revisions import recover
from doctrace.parse.statement import Statement

# Tool names that edit or re-make PDFs rather than generate bank statements.
EDITOR_HINTS = ("edit", "ilovepdf", "smallpdf", "sejda", "pdfescape", "nitro", "pdfelement",
                "icecream", "xodo", "pdf-xchange", "libreoffice", "openoffice", "microsoft word",
                "print to pdf", "quartz", "pages", "canva", "photoshop", "docforge",
                "statement maker", "pdf xpansion")


def _money(text: str | None) -> str:
    return text if text else "(blank)"


def revisions(pd: ParsedDoc) -> list[Finding]:
    """Look inside incremental saves for the earlier versions of the document."""
    if pd.revisions < 2:
        return []
    out = []
    revs = recover(pd)
    # the same change shows up against every version before it
    changes = list({(c.page, c.old, c.new, c.bbox): c for r in revs for c in r.changes}.values())
    for ch in changes[:6]:
        if ch.old and ch.new:
            msg = (f"An earlier version is still inside this file. On page {ch.page + 1}, "
                   f"'{_money(ch.old)}' was changed to '{_money(ch.new)}' after the file "
                   "was first made.")
            sev = 0.95
        elif ch.new:
            msg = f"Text '{ch.new}' was added on page {ch.page + 1} after the file was first made."
            sev = 0.8
        else:
            msg = f"Text '{ch.old}' was removed from page {ch.page + 1} after the file was made."
            sev = 0.8
        out.append(Finding("integrity.revision_change", "integrity", sev, msg, ch.page, ch.bbox,
                           {"old": ch.old, "new": ch.new}))
    if not changes:
        unopened = [r for r in revs if not r.opened]
        if unopened:
            out.append(Finding(
                "integrity.revision_unreadable", "integrity", 0.4,
                f"The file was saved {pd.revisions} times and an earlier version can't be "
                "opened, so changes can't be ruled out.", evidence={"saves": pd.revisions}))
        else:
            out.append(Finding(
                "integrity.resave", "integrity", 0.1,
                f"The file was saved {pd.revisions} times, but no visible text changed. This "
                "is usually harmless, for example removing a password.",
                evidence={"saves": pd.revisions}))
    return out


def editor_metadata(pd: ParsedDoc) -> list[Finding]:
    fields = {k: pd.metadata.get(k, "") for k in ("producer", "creator")}
    hits = {k: v for k, v in fields.items() if any(h in v.lower() for h in EDITOR_HINTS)}
    if not hits:
        return []
    k, v = next(iter(hits.items()))
    return [Finding("integrity.editor_metadata", "integrity", 0.5,
                    f"The file's details name a PDF editing or re-making tool: '{v}'. Banks' "
                    "statement systems don't use these.", evidence={"field": k, "value": v})]


def _moment(value: str) -> datetime | None:
    """A PDF date as a moment in time. The two dates of one file can use different time zones
    (09:00+05'30' and 03:30Z are the same moment). No zone is taken as Indian time."""
    m = re.match(r"D:(\d{8,14})(?:([+-])(\d{2})'?(\d{2})?|(Z))?", value)
    if not m:
        return None
    stamp, sign, hours, minutes, utc = m.groups()
    offset = timedelta(hours=int(hours), minutes=int(minutes or 0)) if hours else (
        timedelta(0) if utc else timedelta(hours=5, minutes=30))
    try:
        return datetime.strptime(stamp.ljust(14, "0"), "%Y%m%d%H%M%S").replace(
            tzinfo=timezone(-offset if sign == "-" else offset))
    except ValueError:
        return None


def dates(pd: ParsedDoc) -> list[Finding]:
    created = pd.metadata.get("creationDate", "")
    modified = pd.metadata.get("modDate", "")
    if not created or not modified or created == modified:
        return []
    made, changed = _moment(created), _moment(modified)
    if not made or not changed or made == changed:
        return []
    if changed < made:
        return [Finding("integrity.dates", "integrity", 0.5,
                        "The file says it was modified before it was created.",
                        evidence={"created": created, "modified": modified})]
    return [Finding("integrity.dates", "integrity", 0.25,
                    "The file was modified after it was created.",
                    evidence={"created": created, "modified": modified})]


def font_copies(pd: ParsedDoc) -> list[Finding]:
    """The same font loaded twice on one page is typical of text added later."""
    for p, objs in enumerate(pd.font_objects):
        counts = Counter(name for _, name in objs)
        dup = sorted(name for name, n in counts.items() if n > 1)
        if dup:
            return [Finding("integrity.font_copies", "integrity", 0.5,
                            f"Page {p + 1} loads the font {', '.join(dup)} more than once, "
                            "which happens when text is added after the page was made.", p,
                            evidence={"fonts": dup})]
    return []


def hidden_text(pd: ParsedDoc, st: Statement | None) -> list[Finding]:
    """Text covered by a white box with different text written on top."""
    out = []
    seen = set()
    pairs = [(a, b) for a, b in st.hidden_words if _same_place(a, b)] if st else []
    for p, words in enumerate(pd.words):
        for box in pd.white_boxes[p] if p < len(pd.white_boxes) else []:
            under = sorted((w for w in words if _inside(w.bbox, box)), key=lambda w: w.order)
            # white table cells are normal; what matters is two words in the same spot
            for i, a in enumerate(under):
                for b in under[i + 1:]:
                    if a.text != b.text and _overlap(a.bbox, b.bbox) > 0.5 \
                            and _same_place(a, b):
                        pairs.append((a, b))
    for hidden, visible in pairs:
        key = (hidden.page, round(hidden.bbox[0]), round(hidden.bbox[1]))
        if key in seen or hidden.text == visible.text:
            continue
        box = any(_inside(hidden.bbox, b) for b in pd.white_boxes[hidden.page])
        if not box and parse_amount(visible.text) is None and _width(visible) < _width(hidden) / 2:
            continue  # most of the 'hidden' word still shows: two columns ran together
        seen.add(key)
        how = "is covered by a white box and" if box else "is still in the file, and"
        out.append(Finding(
            "integrity.hidden_text", "integrity", 0.95,
            f"On page {hidden.page + 1}, '{hidden.text}' {how} "
            f"'{visible.text}' is written on top of it.", hidden.page, visible.bbox,
            {"hidden": hidden.text, "visible": visible.text}))
    return out[:6]


def _same_place(a: Word, b: Word) -> bool:
    """Was one word written over the other? A long description that runs into the next column
    overlaps it too, but starts somewhere else."""
    both_amounts = parse_amount(a.text) is not None and parse_amount(b.text) is not None
    return both_amounts or abs(a.bbox[0] - b.bbox[0]) <= 10


def _width(w: Word) -> float:
    return w.bbox[2] - w.bbox[0]


def _overlap(a, b) -> float:
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    if w <= 0 or h <= 0:
        return 0.0
    small = min((a[2] - a[0]) * (a[3] - a[1]), (b[2] - b[0]) * (b[3] - b[1]))
    return w * h / small if small else 0.0


def _inside(a, box, slack: float = 1.5) -> bool:
    return (a[0] >= box[0] - slack and a[1] >= box[1] - slack and a[2] <= box[2] + slack
            and a[3] <= box[3] + slack)


def typography(st: Statement | None) -> list[Finding]:
    """Amounts whose font or size differs from the rest of the amount columns."""
    if st is None or not st.readable:
        return []
    words = [w for t in st.txns for w in t.amount_words]
    if len(words) < 10:
        return []
    common = Counter((w.font, w.size) for w in words).most_common(1)[0][0]
    odd = [w for w in words if (w.font, w.size) != common]
    if not odd or len(odd) > max(3, len(words) // 10):
        return []  # many differences = a layout feature, not an edit
    return [Finding(
        "integrity.font_mismatch", "integrity", 0.7,
        f"On page {w.page + 1}, the amount '{w.text}' is in a different font or size "
        f"({w.font} {w.size}) from the other amounts ({common[0]} {common[1]}).",
        w.page, w.bbox, {"font": w.font, "size": w.size, "usual": list(common)})
        for w in odd]


def late_text(pd: ParsedDoc, st: Statement | None) -> list[Finding]:
    """Amounts written into the page after everything around them.

    Statement software writes a page in one pass, so neighbouring words are written
    one after another (row by row or column by column). Text an editor adds later is
    appended to the end of the page, far out of order from both its row and column
    neighbours, even when it uses the same font and the arithmetic adds up.
    """
    if st is None or not st.readable:
        return []
    out = []
    for p, words in enumerate(pd.words):
        if len(words) < 40:
            continue
        gap = max(8, len(words) // 10)
        txns = [t for t in st.txns if t.page == p]
        cells = [w for t in txns for w in [*t.amount_words, t.balance_word] if w is not None]
        late = []
        for w in cells:
            same_row = [x for x in words if x is not w and abs(x.yc - w.yc) < 2.5]
            same_col = [x for x in cells if x is not w and abs(x.bbox[2] - w.bbox[2]) < 3]
            near_col = sorted(same_col, key=lambda x: abs(x.yc - w.yc))[:2]
            neighbours = same_row + near_col
            if neighbours and min(abs(x.order - w.order) for x in neighbours) > gap:
                late.append(w)
        if late and len(late) <= len(cells) // 2 + 1:
            first = min(late, key=lambda w: w.yc)
            out.append(Finding(
                "integrity.late_text", "integrity", 0.7 if len(late) > 1 else 0.6,
                f"On page {p + 1}, {len(late)} amount(s), starting with '{first.text}', were "
                "written into the file after the rest of the page, out of the normal order. "
                "This is how text added by an editor looks, even when the totals add up.",
                p, first.bbox, {"count": len(late), "first": first.text}))
    return out[:3]


def rewritten_rows(pd: ParsedDoc, st: Statement | None) -> list[Finding]:
    """Rows from some line down were written into the page after the rest of the table.

    A careful forger changes an amount and then every balance below it, so the sums
    add up. On the page with the change, the rows above it still come from the bank's
    software, but that row and every row below were written in later: after all the
    dates and descriptions of the table. Statement software writes a table in one
    pass, so its balances are either all in step with the text or all written after
    it (column by column). A switch partway down the page is what marks the edit.
    """
    if st is None or not st.readable:
        return []
    for p, words in enumerate(pd.words):
        txns = sorted((t for t in st.txns if t.page == p and t.balance_word and t.row_bbox),
                      key=lambda t: t.row_bbox[1])
        if len(txns) < 4:
            continue
        cells = {id(w) for t in txns for w in [*t.amount_words, t.balance_word]}
        # latest-written description/date word in each row and every row below it
        row_text = [max((w.order for w in words if id(w) not in cells
                         and t.row_bbox[1] - 1 <= w.yc <= t.row_bbox[3] + 1), default=-1)
                    for t in txns]
        below = [max(row_text[i:]) for i in range(len(txns))]
        if min(below) < 0:
            continue
        # The bottom row's balance always comes after its own text, so it proves nothing.
        after = [t.balance_word.order > below[i] for i, t in enumerate(txns)][:-1]
        if not any(after) or all(after):
            continue
        k = after.index(True)
        n = len(after) - k + 1
        if all(after[k:]):  # one switch, from that row to the bottom
            t = txns[k]
            late_amount = next((w for w in t.amount_words if w.order > below[k]), None)
            where = late_amount or t.balance_word
            return [Finding(
                "integrity.rewritten_rows", "integrity", 0.8,
                f"Page {p + 1}, from line {t.line} down (starting at '{where.text}'): {n} "
                "balance(s) were written into the file after the rest of the table, while "
                "the lines above were not. This is "
                "how a careful edit looks: one amount changed, then every balance below it "
                "retyped so the totals still add up.",
                p, where.bbox, {"line": t.line, "rows_rewritten": n,
                                "amount_also_rewritten": late_amount is not None})]
    return []


def run(pd: ParsedDoc, st: Statement | None) -> list[Finding]:
    if pd.ocr:  # only the file's details mean anything; the words came from OCR
        return editor_metadata(pd) + dates(pd)
    return (revisions(pd) + editor_metadata(pd) + dates(pd) + font_copies(pd)
            + hidden_text(pd, st) + typography(st) + late_text(pd, st)
            + rewritten_rows(pd, st))
