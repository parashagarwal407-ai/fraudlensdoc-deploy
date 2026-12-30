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

Columns = dict[str, tuple[float, float]]  # column name -> left and right edge of its heading

DEBIT_WORDS = {"debit", "debits", "withdrawal", "withdrawals", "dr"}
CREDIT_WORDS = {"credit", "credits", "deposit", "deposits", "cr"}
BALANCE_WORDS = {"balance"}
AMOUNT_WORDS = ("amount", "amt")
DIRECTION = {"dr": "debit", "dr.": "debit", "cr": "credit", "cr.": "credit"}
HEADER_BAND = 24.0  # points: a header split over lines still counts as one header
COLUMN_GAP = 15.0  # points between right edges of amounts in different columns
SUFFIX_GAP = 10.0  # a 'Dr' or 'Cr' closer than this to a number belongs to that number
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
    gap_before: bool = False  # the row above can't be compared: unread, or another account
    unsigned: float | None = None  # amount whose column doesn't say debit or credit
    wrapped: str = ""  # the part of the narration printed on lines below this row


@dataclass
class Statement:
    txns: list[Txn] = field(default_factory=list)
    opening_balance: float | None = None
    opening_bbox: Rect | None = None
    opening_page: int | None = None
    closing_balance: float | None = None
    closing_bbox: Rect | None = None
    closing_page: int | None = None
    ifsc_codes: list[str] = field(default_factory=list)
    ifsc_labelled: list[str] = field(default_factory=list)
    period: tuple[date, date] | None = None
    # rows we saw but can't judge: page, box, and the last date printed above them
    unread: list[tuple[int, Rect, date]] = field(default_factory=list)
    hidden_words: list[tuple[Word, Word]] = field(default_factory=list)  # (hidden, visible)

    @property
    def readable(self) -> bool:
        return len(self.txns) >= 3

    @property
    def unread_days(self) -> set[date]:
        return {day for _, _, day in self.unread}


def parse_date(tokens: list[str]) -> tuple[date | None, int]:
    """Parse a date from the start of a row. Returns (date, tokens used)."""
    if not tokens or not tokens[0][:1].isdigit():
        return None, 0
    t = tokens[0]
    for fmt in ("%d-%m-%Y", "%d/%m/%Y", "%d-%m-%y", "%d/%m/%y", "%d-%b-%Y", "%d-%b-%y", "%d.%m.%Y",
                "%Y-%m-%d"):
        try:
            return datetime.strptime(t, fmt).date(), 1
        except ValueError:
            pass
    if len(tokens) >= 3 and t.isdigit() and tokens[1][:3].lower() in MONTHS and tokens[2].isdigit():
        try:
            year = int(tokens[2]) + (2000 if len(tokens[2]) == 2 else 0)
            return date(year, MONTHS[tokens[1][:3].lower()], int(t)), 3
        except (ValueError, OverflowError):  # a reference number can follow '12 MAR'
            return None, 0
    if len(tokens) > 1 and t.isdigit() and len(t) <= 5:  # a serial number before the date
        d, used = parse_date(tokens[1:])
        return d, used + 1 if d else 0
    return None, 0


def _direction(text: str) -> str | None:
    return DIRECTION.get(text.lower().strip("()"))


def _suffix(row: list[Word], w: Word) -> tuple[str | None, Word | None]:
    """The Dr/Cr that belongs to a number: attached ('500.00Dr') or just right of it.
    Returns (direction, the separate word holding it)."""
    if w.text[-2:].lower() in ("dr", "cr"):
        return _direction(w.text[-2:]), None
    i = row.index(w) + 1
    if i < len(row) and row[i].bbox[0] - w.bbox[2] <= SUFFIX_GAP:
        return _direction(row[i].text), row[i] if _direction(row[i].text) else None
    return None, None


def _balance(row: list[Word], w: Word) -> float:
    """A balance with its sign: 'Dr' means the account is overdrawn."""
    value = parse_amount(w.text, whole=True)
    return -abs(value) if _suffix(row, w)[0] == "debit" else value


def _amount_side(row: list[Word], w: Word, taken: Word | None) -> str | None:
    """Whether an amount is a debit or credit, from its own Dr/Cr. The word may also be a
    doctor in the description, or belong to the balance (`taken`), so the nearest one counts."""
    own = _suffix(row, w)[0]
    if own:
        return own
    marks = [x for x in row if x is not taken and _direction(x.text)]
    return _direction(min(marks, key=lambda x: abs(x.xc - w.xc)).text) if marks else None


def _labelled_balance(row: list[Word], label: str) -> Word | None:
    """The amount after 'Opening' or 'Closing'. One line can hold several labelled amounts
    ('Opening Balance 10.00 Total Debit 4.00 ...'), so stop at the next label."""
    at = next((i for i, w in enumerate(row) if label in w.text.lower()), len(row))
    found = None
    for w in row[at + 1:]:
        if parse_amount(w.text, whole=True) is not None:
            found = w
        elif found and w.text.strip(".:-()").isalpha() and not _direction(w.text):
            break
    return found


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


def _header_columns(page_rows: list[list[Word]]) -> tuple[int, Columns] | None:
    """Find the table header; return (index of its last row, the edges of each column heading).

    Columns are debit, credit and balance, or amount (with a Dr/Cr marker) and balance.
    A summary box ('Total Debit, Total Credit, Closing Balance') looks the same, so the
    heading closest above the most dated rows is the one used.
    """
    dated = [i for i, row in enumerate(page_rows) if parse_date([w.text for w in row])[0]
             and any(parse_amount(w.text) is not None for w in row)]
    best: tuple[tuple[int, int, int], Columns] | None = None
    for i, row in enumerate(page_rows):
        top = row[0].bbox[1]
        band = [(j, w) for j in range(i, min(i + 4, len(page_rows)))
                if page_rows[j][0].bbox[1] - top <= HEADER_BAND for w in page_rows[j]]
        cols: Columns = {}
        at: dict[str, int] = {}  # which row of the band each column name was found on
        # top row first: 'Opening Balance' just below the header must not become a column
        for j, w in sorted(band, key=lambda jw: (jw[0], jw[1].bbox[0])):
            t = w.text.lower().strip(".:()")
            name = ("debit" if t in DEBIT_WORDS else "credit" if t in CREDIT_WORDS
                    else "balance" if t in BALANCE_WORDS
                    else "amount" if t.startswith(AMOUNT_WORDS) else None)
            if name and name not in cols:
                cols[name], at[name] = (w.bbox[0], w.bbox[2]), j
        for names in (("debit", "credit", "balance"), ("amount", "balance")):
            if set(names) <= cols.keys() and cols[names[-2]][1] < cols["balance"][1]:
                last = max(at[n] for n in names)
                below = sum(k > last for k in dated)
                if (below or not dated) and (best is None or (below, last, i) > best[0]):
                    best = (below, last, i), {n: cols[n] for n in names}
                break
    return (best[0][1], best[1]) if best else None


def _column(w: Word, cols: Columns) -> str:
    """The column a number belongs to. Its heading may sit at the left, middle or right of
    the column: first the headings above the number, then the heading it follows."""
    x0, _, x1, _ = w.bbox
    over = [c for c, (a, b) in cols.items() if x0 < b and a < x1]
    if not over:
        lefts = sorted(a for a, b in cols.values() if b > a)
        over = [c for c, (a, b) in cols.items() if b > a and a <= x0
                and x1 <= next((n for n in lefts if n > a), x1)]
    return min(over or cols, key=lambda c: abs(cols[c][1] - x1))


def _clusters(xs: list[float]) -> list[list[float]]:
    out: list[list[float]] = []
    for x in sorted(xs):
        if out and x - out[-1][-1] <= COLUMN_GAP:
            out[-1].append(x)
        else:
            out.append([x])
    return out


def _infer_columns(pd: ParsedDoc) -> Columns | None:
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
    names = {2: ("debit", "credit"), 1: ("amount",)}.get(len(cols))
    if names is None:
        return None
    edges = [*(max(c) for c in cols), bal_x]
    return {n: (x, x) for n, x in zip((*names, "balance"), edges, strict=True)}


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
    gap = section = False  # before the next row: something unread, or another account's table
    below = (0.0, 0.0)  # where a wrapped description line starts, and the latest it can start
    late = False  # the opening balance was printed below the rows it belongs to
    for p, words in enumerate(pd.words):
        gap = gap or (p in pd.unread_pages and bool(st.txns))
        page_rows = rows(words)
        found = headers[p]
        start = 0
        if found:
            start, cols, inferred = found[0] + 1, found[1], False
        if not st.txns:
            st.period = st.period or _period(page_rows[:start] if cols else page_rows)
        if cols is None:
            continue
        left = min(a for a, _ in cols.values())
        right = max(b for _, b in cols.values()) + COLUMN_GAP
        line = 0
        for row in page_rows[start:]:
            row = _dedupe_overlays(row, st)
            tokens = [w.text for w in row]
            lower = " ".join(tokens).lower()
            # whole numbers count only under an amount column, so account numbers do not
            amounts = [w for w in row if parse_amount(w.text) is not None or (
                not inferred and w.bbox[2] > left and w.bbox[0] < right
                and parse_amount(w.text, whole=True) is not None)]
            inside = [w for w in amounts if w.bbox[2] > left]
            if not inferred and any(_column(w, cols) != "balance" for w in inside):
                amounts = inside  # a number left of the amount columns is in the description
            d, used = parse_date(tokens)
            # a transaction can mention 'loan closing'; a balance line has one amount
            if "bal" in lower and (d is None or (len(amounts) == 1 and _column(
                    amounts[0], cols) == "balance")):
                opening = _labelled_balance(row, "opening")
                closing = _labelled_balance(row, "closing")
                if opening:
                    value = _balance(row, opening)
                    if st.txns and value not in (st.opening_balance, _last_balance(st)):
                        section = True
                    if st.opening_balance is None:
                        st.opening_balance, late = value, bool(st.txns)
                        st.opening_bbox, st.opening_page = opening.bbox, p
                if closing:  # an unread row just above it leaves nothing to compare it with
                    st.closing_balance = None if gap else _balance(row, closing)
                    st.closing_bbox, st.closing_page = closing.bbox, p
                if opening or closing:
                    continue
            if not st.txns and d is None and not st.period:
                st.period = _period([row])
            if d is None:
                if st.txns and st.txns[-1].page == p and not amounts and tokens:
                    x, y = row[0].bbox[0], row[0].bbox[1]
                    if x < below[0] - 3 or y > below[1]:
                        continue  # a page footer
                    below = below[0], 2 * row[0].bbox[3] - y
                    st.txns[-1].narration += " " + " ".join(tokens)  # wrapped narration
                    st.txns[-1].wrapped += " " + " ".join(tokens)
                    continue
                if not st.txns or len(amounts) < 2 or "total" in lower or _column(
                        amounts[-1], cols) != "balance" or _balance(
                        row, amounts[-1]) == _last_balance(st):
                    continue
                if gap or pd.ocr or not _follows(st, row, amounts):  # a scan may hide the date
                    # it moves the balance in a way we can't explain: don't judge the next sum
                    gap = True
                    st.unread.append((p, _union([w.bbox for w in row]), st.txns[-1].date))
                    continue
                d = st.txns[-1].date  # the date is printed once for several rows
            if not amounts:
                continue
            if inferred:  # no header to trust: ignore numbers far from any column
                amounts = [w for w in amounts
                           if min(abs(x - w.bbox[2]) for _, x in cols.values()) <= COLUMN_GAP]
                if not amounts:
                    continue
            line += 1
            index += 1
            txn = Txn(index, p, line, d, " ".join(
                w.text for w in row[used:] if w not in amounts), None, None, None)
            if section:
                st.closing_balance = None  # it belonged to the account above
                if late:
                    st.opening_balance = None  # one per account, so none fits every row
            txn.gap_before = gap or section
            gap = section = False
            in_balance = [w for w in amounts if _column(w, cols) == "balance"]
            taken = _suffix(row, in_balance[-1])[1] if in_balance else None
            for w in amounts:
                col = _column(w, cols)
                if col == "balance":
                    txn.balance, txn.balance_text = _balance(row, w), w.text
                    txn.balance_bbox, txn.balance_word = w.bbox, w
                    continue
                value = parse_amount(w.text, whole=True)
                side = _amount_side(row, w, taken) if col == "amount" else col
                if side:
                    setattr(txn, side, value)
                else:
                    txn.unsigned = value
                txn.amount_text, txn.amount_bbox = w.text, w.bbox
                txn.amount_words.append(w)
            txn.row_bbox = _union([w.bbox for w in row])
            text = next((w for w in row[used:] if w not in amounts), row[0])
            below = text.bbox[0], 2 * txn.row_bbox[3] - txn.row_bbox[1]  # one line's space
            st.txns.append(txn)
    debits = [t for t in st.txns if t.debit]
    if all(t.debit < 0 for t in debits):  # this bank prints money going out with a minus
        for t in debits:
            t.debit = -t.debit
    _newest_last(st)
    _sign_unsigned(st)
    return st


def _follows(st: Statement, row: list[Word], amounts: list[Word]) -> bool:
    """Does a row without a date fit the row above it? Listed oldest first, its own amount leads
    from that balance to this one; newest first, the amount of the row above does."""
    above, balance = st.txns[-1], _balance(row, amounts[-1])
    if above.balance is None:
        return False
    own = [abs(parse_amount(w.text, whole=True)) for w in amounts[:-1]]
    theirs = [abs(x) for x in (above.debit, above.credit, above.unsigned) if x]
    return any(abs(abs(balance - above.balance) - x) <= 0.011 for x in [*own, *theirs])


def _last_balance(st: Statement) -> float | None:
    return next((t.balance for t in reversed(st.txns) if t.balance is not None), None)


def _period(page_rows: list[list[Word]]) -> tuple[date, date] | None:
    """The period the statement says it covers, from the lines above its first transaction."""
    for row in page_rows:
        tokens = [w.text for w in row]
        if "period" not in " ".join(tokens).lower():
            continue
        dates, k = [], 0
        while k < len(tokens):
            d, used = parse_date(tokens[k:])
            dates += [d] if d else []
            k += used or 1
        if len(dates) >= 2 and dates[0] <= dates[1]:
            return dates[0], dates[1]
    return None


def _adds_up(txns: list[Txn]) -> int:
    """How many rows follow from the row before them."""
    good = 0
    for a, b in zip(txns, txns[1:], strict=False):
        if a.balance is not None and b.balance is not None:
            moves = ([b.unsigned, -b.unsigned] if b.unsigned is not None
                     else [(b.credit or 0) - (b.debit or 0)])
            good += any(abs(a.balance + m - b.balance) <= 0.011 for m in moves)
    return good


def _newest_last(st: Statement) -> None:
    """Some banks list the newest transaction first; put rows in date order for the checks."""
    dates = [t.date for t in st.txns if t.date]
    up = sum(b > a for a, b in zip(dates, dates[1:], strict=False))
    down = sum(b < a for a, b in zip(dates, dates[1:], strict=False))
    if up == down:  # for example, every row on one day: let the balances decide
        up, down = _adds_up(st.txns), _adds_up(st.txns[::-1])
    if down > up:
        gaps = [t.gap_before for t in st.txns]
        for t, below in zip(st.txns, [*gaps[1:], False], strict=True):
            t.gap_before = below  # the gap is now on the other side of it
        st.txns.reverse()
        for i, t in enumerate(st.txns, 1):
            t.index = i
        st.opening_balance = None  # a balance printed above a newest-first table isn't opening
