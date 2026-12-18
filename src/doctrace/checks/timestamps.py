"""Payment references that carry their own date.

Two Indian reference formats contain the day the payment was made:
  - a 22-character NEFT/RTGS UTR: bank code, channel letter, a digit, YYYYMMDD, 8 digits;
  - a 12-digit UPI/IMPS reference (RRN) in its older form: last digit of the year, day of the
    year (001-366), then 8 digits. Newer UPI references may be a plain running number, so one
    reference without a date means nothing.
Someone who invents or copies rows rarely knows this, so the references give them away even
when the page looks perfect, the sums add up, or the statement is only a scan.
"""

from __future__ import annotations

import re
from dataclasses import replace
from datetime import date, timedelta

from doctrace.finding import Finding
from doctrace.parse.statement import Statement, Txn

UTR22 = re.compile(r"[A-Z]{4}[NRH]\d(20\d{2})(\d{2})(\d{2})\d{8}(?!\d)")
RRN12 = re.compile(r"(?<!\d)(\d{12})(?!\d)")
SLACK_DAYS = 3  # bank holidays and late posting
MIN_REFS = 40  # fewer UPI references than this can't show a pattern
# Invented digits hit a date within the slack about 7 times in 3,650.
MAX_CHANCE_SHARE = 0.02


def utr_date(narration: str) -> tuple[str, date | None] | None:
    m = UTR22.search(narration.upper().replace(" ", ""))
    if not m:
        return None
    try:
        return m.group(0), date(*map(int, m.groups()))
    except ValueError:
        return m.group(0), None


def rrn_date(ref: str, near: date) -> date | None:
    """The date a 12-digit reference would encode, in the year closest to `near`."""
    day = int(ref[1:4])
    if not 1 <= day <= 366:
        return None
    years = [y for y in range(near.year - 5, near.year + 6) if y % 10 == int(ref[0])]
    return min((date(y, 1, 1) + timedelta(days=day - 1) for y in years),
               key=lambda d: abs(d - near))


def _rrn(t: Txn) -> str | None:
    text = t.narration.upper().replace(" ", "")
    if "UPI" not in text and "IMPS" not in text:
        return None
    m = RRN12.search(text)
    return m.group(1) if m else None


def _neighbours_text(st: Statement, i: int, ref: str, when: date | None) -> bool:
    """Some banks centre the date on a description of several lines, so the lines just below
    one row can belong to the next. Such a reference fits the neighbour's date."""
    if when is None or ref in st.txns[i].narration.upper().removesuffix(
            st.txns[i].wrapped.upper()).replace(" ", ""):
        return False
    near = [t.date for t in (*st.txns[max(0, i - 1):i], *st.txns[i + 1:i + 2]) if t.date]
    return any(abs((when - d).days) <= SLACK_DAYS for d in near)


def utr_mismatch(st: Statement) -> list[Finding]:
    bad = []
    for i, t in enumerate(st.txns):
        hit = utr_date(t.narration) if t.date else None
        if hit and (hit[1] is None or abs((hit[1] - t.date).days) > SLACK_DAYS) \
                and not _neighbours_text(st, i, *hit):
            bad.append((t, *hit))
    if not bad:
        return []
    t, ref, when = bad[0]
    says = f"says {when:%d-%m-%Y}" if when else "contains an impossible date"
    return [Finding(
        "integrity.reference_date", "integrity", 0.8 if len(bad) > 1 else 0.65,
        f"Page {t.page + 1}, line {t.line}: the NEFT/RTGS reference {says}, but the row is dated "
        f"{t.date:%d-%m-%Y}. These references contain the payment's own date. "
        f"{len(bad)} row(s) have this problem.",
        t.page, t.row_bbox, {"reference": ref, "line": t.line, "count": len(bad)})]


def rrn_pattern(st: Statement) -> list[Finding]:
    refs = [(t, r) for t in st.txns if t.date and (r := _rrn(t))]
    if len(refs) < MIN_REFS:
        return []
    dated = sum(1 for t, r in refs
                if (d := rrn_date(r, t.date)) and abs((d - t.date).days) <= SLACK_DAYS)
    if dated / len(refs) > MAX_CHANCE_SHARE:
        return []
    return [Finding(
        "integrity.reference_pattern", "integrity", 0.6,
        f"None of the date patterns expected in UPI/IMPS references are here: {dated} of "
        f"{len(refs)} references contain their own payment date, no more than invented numbers "
        "would by chance.", evidence={"dated": dated, "references": len(refs)})]


def run(st: Statement, ocr: bool = False) -> list[Finding]:
    if ocr:  # one misread digit could move a date, so a single reference isn't enough, and
        # references aren't read a second time as the sums are: they only add a question
        found = [f for f in utr_mismatch(st) if f.evidence["count"] > 1] + rrn_pattern(st)
        return [replace(f, severity=0.3) for f in found]
    return utr_mismatch(st) + rrn_pattern(st)
