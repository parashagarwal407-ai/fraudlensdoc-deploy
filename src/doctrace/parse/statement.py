"""Read the transaction table of a bank statement from positioned words.

Three layouts are handled, all without bank-specific positions:
  - column headers Debit/Withdrawal, Credit/Deposit and Balance, on one line or several;
  - a single Amount column with a Dr/Cr marker, and a Balance column;
  - no usable header: the columns are inferred from where amounts sit in dated rows
    (the right-most amount is the balance; debits are left of credits).
If a layout can't be read, it returns a Statement with no rows and the checks that
need rows simply don't run.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime

from doctrace.money import parse_amount
from doctrace.parse.pdf import ParsedDoc, Rect, Word, rows

DEBIT_WORDS = {"debit", "debits", "withdrawal", "withdrawals", "dr"}
CREDIT_WORDS = {"credit", "credits", "deposit", "deposits", "cr"}
BALANCE_WORDS = {"balance"}
AMOUNT_WORDS = ("amount", "amt")
DIRECTION = {"dr": "debit", "dr.": "debit", "cr": "credit", "cr.": "credit"}
HEADER_BAND = 24.0  # points: a header split over lines still counts as one header
COLUMN_GAP = 15.0  # points between right edges of amounts in different columns
IFSC_RE = re.compile(r"\b[A-Z]{4}0[A-Z0-9]{6}\b")
IFSC_LABELLED = re.compile(r"IFSC(?:\s*Code)?\s*[:\-]?\s*([A-Z0-9]{6,14})", re.IGNORECASE)
MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


@dataclass
class Txn:
    index: int  # 1-based position in the whole statement
    page: int
    line: int  # 1-based line number within the page's table
    date: date | None
    narration: str
    debit: float | None
    credit: float | None
    balance: float | None
    balance_text: str = ""
    amount_text: str = ""
    balance_bbox: Rect | None = None
    amount_bbox: Rect | None = None
    row_bbox: Rect | None = None
    amount_words: list[Word] = field(default_factory=list)
    balance_word: Word | None = None
    gap_before: bool = False  # a scanned row just above this one couldn't be read
    unsigned: float | None = None  # amount whose column doesn't say debit or credit


@dataclass
class Statement:
    txns: list[Txn] = field(default_factory=list)
    opening_balance: float | None = None
    opening_bbox: Rect | None = None
    opening_page: int | None = None
    closing_balance: float | None = None
    ifsc_codes: list[str] = field(default_factory=list)
    ifsc_labelled: list[str] = field(default_factory=list)
    period: tuple[date, date] | None = None
    hidden_words: list[tuple[Word, Word]] = field(default_factory=list)  # (hidden, visible)

    @property
    def readable(self) -> bool:
        return len(self.txns) >= 3


def parse_date(tokens: list[str]) -> tuple[date | None, int]:
    """Parse a date from the start of a row. Returns (date, tokens used)."""
    if not tokens:
        return None, 0
    t = tokens[0]
    for fmt in ("%d-%m-%Y", "%d/%m/%Y", "%d-%m-%y", "%d/%m/%y", "%d-%b-%Y", "%d-%b-%y", "%d.%m.%Y"):
        try:
            return datetime.strptime(t, fmt).date(), 1
        except ValueError:
            pass
    if len(tokens) >= 3 and t.isdigit() and tokens[1][:3].lower() in MONTHS and tokens[2].isdigit():
        try:
            year = int(tokens[2]) + (2000 if len(tokens[2]) == 2 else 0)
            return date(year, MONTHS[tokens[1][:3].lower()], int(t)), 3
        except ValueError:
            return None, 0
    return None, 0


def _union(boxes: list[Rect]) -> Rect:
    return (min(b[0] for b in boxes), min(b[1] for b in boxes),
            max(b[2] for b in boxes), max(b[3] for b in boxes))


def _overlap_ratio(a: Rect, b: Rect) -> float:
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    if w <= 0 or h <= 0:
        return 0.0
    area = min((a[2] - a[0]) * (a[3] - a[1]), (b[2] - b[0]) * (b[3] - b[1]))
    return (w * h) / area if area else 0.0


def _header_columns(page_rows: list[list[Word]]) -> tuple[int, dict[str, float]] | None:
    """Find the table header; return (index of its last row, right edge x of each column).

    Columns are debit, credit and balance, or amount (with a Dr/Cr marker) and balance.
    """
    for i, row in enumerate(page_rows):
        top = row[0].bbox[1]
        band = [(j, w) for j in range(i, min(i + 4, len(page_rows)))
                if page_rows[j][0].bbox[1] - top <= HEADER_BAND for w in page_rows[j]]
        cols: dict[str, float] = {}
        at: dict[str, int] = {}  # which row of the band each column name was found on
        for j, w in sorted(band, key=lambda jw: jw[1].bbox[0]):
            t = w.text.lower().strip(".:()")
            name = ("debit" if t in DEBIT_WORDS else "credit" if t in CREDIT_WORDS
                    else "balance" if t in BALANCE_WORDS
                    else "amount" if t.startswith(AMOUNT_WORDS) else None)
            if name and name not in cols:
                cols[name], at[name] = w.bbox[2], j
        for names in (("debit", "credit", "balance"), ("amount", "balance")):
            if set(names) <= cols.keys() and cols[names[-2]] < cols["balance"]:
                return max(at[n] for n in names), {n: cols[n] for n in names}
    return None


def _clusters(xs: list[float]) -> list[list[float]]:
    out: list[list[float]] = []
    for x in sorted(xs):
        if out and x - out[-1][-1] <= COLUMN_GAP:
            out[-1].append(x)
        else:
            out.append([x])
    return out


def _infer_columns(pd: ParsedDoc) -> dict[str, float] | None:
    """No header found: infer the amount columns from rows that start with a date."""
    balance_x, other_x = [], []
    for words in pd.words:
        for row in rows(words):
            if parse_date([w.text for w in row])[0] is None:
                continue
            amounts = [w for w in row if parse_amount(w.text) is not None]
            if len(amounts) < 2:
                continue
            balance_x.append(amounts[-1].bbox[2])
            other_x += [w.bbox[2] for w in amounts[:-1]]
    if len(balance_x) < 3:
        return None
    balance = max(_clusters(balance_x), key=len)
    # columns used by at least 5% of rows; ignore stray numbers in descriptions
    cols = [c for c in _clusters(other_x) if len(c) >= max(2, 0.05 * len(balance_x))]
    if not cols:
        return None
    bal_x = sum(balance) / len(balance)
    cols = [c for c in cols if max(c) < min(balance) - COLUMN_GAP][-2:]
    if len(cols) == 2:
        return {"debit": max(cols[0]), "credit": max(cols[1]), "balance": bal_x}
    if len(cols) == 1:
        return {"amount": max(cols[0]), "balance": bal_x}
    return None


def _sign_unsigned(st: Statement) -> None:
    """Amounts from a column that doesn't say debit or credit: decide once, for the whole
    column, by which reading makes more balances add up. One edited row can't flip it."""
    votes = {"debit": 0, "credit": 0}
    prev = st.opening_balance
    for t in st.txns:
        if t.unsigned is not None and prev is not None and t.balance is not None:
            if abs(prev - t.unsigned - t.balance) <= 0.011:
                votes["debit"] += 1
            elif abs(prev + t.unsigned - t.balance) <= 0.011:
                votes["credit"] += 1
        if t.balance is not None:
            prev = t.balance
    if votes["debit"] == votes["credit"]:
        return
    side = max(votes, key=votes.get)
    for t in st.txns:
        if t.unsigned is not None:
            setattr(t, side, t.unsigned)
            t.unsigned = None


def _dedupe_overlays(row: list[Word], st: Statement) -> list[Word]:
    """If two words sit on top of each other, keep the one drawn last (the visible one)."""
    keep: list[Word] = []
    for w in sorted(row, key=lambda w: w.order):
        clash = next((k for k in keep if _overlap_ratio(k.bbox, w.bbox) > 0.5), None)
        if clash is not None:
            keep.remove(clash)
            st.hidden_words.append((clash, w))
        keep.append(w)
    return sorted(keep, key=lambda w: w.bbox[0])


def parse_statement(pd: ParsedDoc) -> Statement:
    st = Statement()
    text = pd.text()
    st.ifsc_codes = sorted(set(IFSC_RE.findall(text)))
    st.ifsc_labelled = [m.group(1) for m in IFSC_LABELLED.finditer(text)]

    headers = [_header_columns(rows(words)) for words in pd.words]
    # No header on the first page: infer columns (a later "header" may be a summary box)
    cols = None if not headers or headers[0] else _infer_columns(pd)
    inferred = cols is not None
    index = 0
    for p, words in enumerate(pd.words):
        page_rows = rows(words)
        found = headers[p]
        start = 0
        if found:
            start, cols, inferred = found[0] + 1, found[1], False
        if cols is None:
            continue
        line = 0
        for row in page_rows[start:]:
            row = _dedupe_overlays(row, st)
            tokens = [w.text for w in row]
            lower = " ".join(tokens).lower()
            amounts = [w for w in row if parse_amount(w.text) is not None]
            if st.period is None and "period" in lower:
                dates = []
                for k in range(len(tokens)):
                    d, _ = parse_date(tokens[k:])
                    if d:
                        dates.append(d)
                if len(dates) >= 2:
                    st.period = (dates[0], dates[1])
            if "opening" in lower and amounts and st.opening_balance is None:
                st.opening_balance = parse_amount(amounts[-1].text)
                st.opening_bbox, st.opening_page = amounts[-1].bbox, p
                continue
            if "closing" in lower and amounts:
                st.closing_balance = parse_amount(amounts[-1].text)
                continue
            d, used = parse_date(tokens)
            if d is None:
                if st.txns and st.txns[-1].page == p and not amounts and tokens:
                    st.txns[-1].narration += " " + " ".join(tokens)  # wrapped narration
                continue
            if not amounts:
                continue
            if inferred:  # no header to trust: ignore numbers far from any column
                amounts = [w for w in amounts
                           if min(abs(x - w.bbox[2]) for x in cols.values()) <= COLUMN_GAP]
                if not amounts:
                    continue
            line += 1
            index += 1
            txn = Txn(index, p, line, d, " ".join(
                w.text for w in row[used:] if w not in amounts), None, None, None)
            marker = next((DIRECTION[w.text.lower()] for w in row
                           if w.text.lower() in DIRECTION), None)
            for w in amounts:
                col = min(cols, key=lambda c: abs(cols[c] - w.bbox[2]))
                value = parse_amount(w.text)
                if col == "balance":
                    txn.balance, txn.balance_text, txn.balance_bbox = value, w.text, w.bbox
                    txn.balance_word = w
                    continue
                if col == "amount":
                    if marker:
                        setattr(txn, marker, value)
                    else:
                        txn.unsigned = value
                else:
                    setattr(txn, col, value)
                txn.amount_text, txn.amount_bbox = w.text, w.bbox
                txn.amount_words.append(w)
            txn.row_bbox = _union([w.bbox for w in row])
            st.txns.append(txn)
    _newest_last(st)
    _sign_unsigned(st)
    return st


def _newest_last(st: Statement) -> None:
    """Some banks list the newest transaction first; put rows in date order for the checks."""
    dates = [t.date for t in st.txns if t.date]
    up = sum(b > a for a, b in zip(dates, dates[1:], strict=False))
    down = sum(b < a for a, b in zip(dates, dates[1:], strict=False))
    if down > up:
        st.txns.reverse()
        for i, t in enumerate(st.txns, 1):
            t.index = i
        st.opening_balance = None  # a balance printed above a newest-first table isn't opening
