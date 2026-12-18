"""Account Aggregator (AA) step-up: compare an uploaded statement with the bank's own data.

Some forgeries can't be proved from the file alone: if a forger writes exactly the bytes the
bank would have written for other transactions, no file check can tell. Data sent by the bank
through the AA network can. This module does the comparison once that data exists.

Only a lender regulated by RBI, SEBI, IRDAI or PFRDA can receive live AA data, so this repo
ships a simulator (bench/stress.py) and reads the same transaction fields AA deposits use:
type, amount, currentBalance, valueDate, narration, reference.
"""

from __future__ import annotations

import json
import math
import re
import unicodedata
from calendar import monthrange
from collections import defaultdict, deque
from dataclasses import dataclass, replace
from datetime import date, datetime
from difflib import SequenceMatcher
from typing import Any

from doctrace.finding import Finding
from doctrace.money import format_inr
from doctrace.parse.statement import Statement, Txn, parse_date
from doctrace.router import Action, route
from doctrace.score.combiner import WRAPPER, combine

SAME_ACCOUNT = 0.2  # fewer shared rows than this: the data is for another account or period
TOLERANCE = 0.011
ORDER: tuple[Action, ...] = ("continue", "aa_step_up", "manual_review", "hold")
# Doubts about who made the file. Honest people cause them too, and they stop mattering once the
# numbers come from the bank.
ABOUT_ORIGIN = WRAPPER | {"integrity.scan_origin", "integrity.ifsc_unknown"}
ABOUT_ROWS = {"integrity.date_order", "integrity.date_period", "integrity.income_jump"}
ABOUT_REFERENCES = {"integrity.reference_date", "integrity.reference_format",
                    "integrity.reference_pattern"}
WHOLE_PAGE = {"integrity.late_text", "integrity.rewritten_rows"}


@dataclass(frozen=True)
class AATxn:
    when: date
    side: str  # "debit" or "credit"
    amount: float
    balance: float | None
    narration: str = ""
    reference: str = ""


class BankRecord(list):
    """The bank's rows, and the dates the reply says it covers (None if it doesn't say)."""

    start: date | None = None
    end: date | None = None


def _day(text: Any) -> date:
    return datetime.fromisoformat(str(text)[:10]).date()


def _rupees(value: Any) -> float:
    amount = round(float(value), 2)
    if not math.isfinite(amount):
        raise ValueError("not an amount")
    return amount


def load(source: str | bytes | dict[str, Any]) -> list[AATxn]:
    """Read AA deposit transactions from JSON. Raises ValueError if it isn't AA data."""
    try:
        raw = source if isinstance(source, dict) else json.loads(source)
        node = raw.get("Account", raw)
        box = {k.lstrip("_@"): v for k, v in node["Transactions"].items()}
        out, seen = BankRecord(), set()
        out.start, out.end = (_day(box[k]) if box.get(k) else None
                              for k in ("startDate", "endDate"))
        for r in box["Transaction"]:
            r = {k.lstrip("_@"): v for k, v in r.items()}
            side = {"CREDIT": "credit", "DEBIT": "debit"}[str(r["type"]).upper()]
            bal = r.get("currentBalance")
            row = AATxn(_day(r["valueDate"]), side, _rupees(r["amount"]),
                        None if bal in (None, "") else _rupees(bal),
                        str(r.get("narration") or ""), str(r.get("reference") or ""))
            if r.get("txnId") and (r["txnId"], row) in seen:
                continue  # the same transaction sent twice
            seen.add((r.get("txnId"), row))
            out.append(row)
    except (KeyError, TypeError, AttributeError, ValueError, OverflowError,
            RecursionError) as exc:
        raise ValueError("This isn't Account Aggregator deposit data.") from exc
    if not out:
        raise ValueError("The Account Aggregator data has no transactions.")
    return out


def dump(st: Statement, masked_account: str = "XXXXXXXX0000") -> dict[str, Any]:
    """A simulated AA response for a statement known to be genuine (demo and benchmark only)."""
    rows = []
    for t in st.txns:
        side = "credit" if t.credit is not None else "debit"
        rows.append({"type": side.upper(), "amount": f"{getattr(t, side):.2f}",
                     "currentBalance": "" if t.balance is None else f"{t.balance:.2f}",
                     "valueDate": t.date.isoformat(), "narration": t.narration,
                     "reference": "", "txnId": f"SIM{t.index:05d}"})
    days = [t.date for t in st.txns if t.date]
    period = {}
    if days:  # whole months, as statements are issued
        first, last = min(days), max(days)
        start, end = st.period or (first.replace(day=1), last.replace(
            day=monthrange(last.year, last.month)[1]))
        period = {"startDate": start.isoformat(), "endDate": end.isoformat()}
    return {"Account": {"type": "deposit", "maskedAccNumber": masked_account,
                        "simulated": True, "Transactions": {**period, "Transaction": rows}}}


def _key(when: date, side: str, amount: float) -> tuple[str, str, int]:
    return when.isoformat(), side, round(amount * 100)


def _txn_key(t: Txn) -> tuple[str, str, int]:
    side = "credit" if t.credit is not None else "debit"
    return _key(t.date or date.min, side, getattr(t, side) or 0.0)


def _reach(bank: list[AATxn]) -> tuple[date, date]:
    """The first and last day the bank's data can speak for."""
    days = [b.when for b in bank]
    start, end = getattr(bank, "start", None), getattr(bank, "end", None)
    return (min([*days, *([start] if start else [])], default=date.max),
            max([*days, *([end] if end else [])], default=date.min))


def _near(a: float | None, b: float | None) -> bool:
    return a is not None and b is not None and abs(a - b) <= TOLERANCE


def _plain(text: str) -> str:
    """Letters and digits only, so spacing and punctuation don't count as differences."""
    return "".join(c for c in unicodedata.normalize("NFKC", text).casefold() if c.isalnum())


def _reworded(t: Txn, b: AATxn, scan: bool, last_on_page: bool) -> bool:
    """Does the document's description say something the bank's doesn't?

    A shortened description is fine. On a scan some letters are misread, so only a mostly
    different text counts.
    """
    ours, theirs = _plain(t.narration), _plain(b.narration)
    if not ours or not theirs or ours in theirs:
        return False
    if last_on_page and ours.startswith(theirs):
        return False  # the page's footer gets read as part of its last row
    theirs += _plain(b.reference)
    if scan:
        return SequenceMatcher(None, ours[:200], theirs[:200], autojunk=False).ratio() < 0.5
    return any(_plain(word) not in theirs
               for word in re.findall(r"[^\W\d_]{3,}|\d{6,}", t.narration))


def _pair(rows: list[Txn], span: list[AATxn]) -> tuple[dict[int, AATxn], list[AATxn]]:
    """Find each row's counterpart in the bank's data, in whatever order the bank lists a day.

    Rows equal in day, direction and amount are matched first (closest balance and description
    first); then rows of the same day and direction whose amount differs. Returns the
    counterpart of each row by position, and the bank rows nobody claimed.
    """
    ours = [(*_txn_key(t), t.balance, _plain(t.narration)) for t in rows]
    theirs = [(*_key(b.when, b.side, b.amount), b.balance, _plain(b.narration)) for b in span]
    found: dict[int, AATxn] = {}
    used: set[int] = set()
    for parts in ((0, 1, 2, 3, 4), (0, 1, 2, 3), (0, 1, 2, 4), (0, 1, 2), (0, 1, 4), (0, 1)):
        waiting: dict[tuple, deque[int]] = defaultdict(deque)
        for j, sig in enumerate(theirs):
            if j not in used:
                waiting[tuple(sig[p] for p in parts)].append(j)
        for i, sig in enumerate(ours):
            same = waiting.get(tuple(sig[p] for p in parts))
            if i not in found and same:
                j = same.popleft()
                found[i] = span[j]
                used.add(j)
    return found, [b for j, b in enumerate(span) if j not in used]


def _align(st: Statement, bank: list[AATxn]
           ) -> tuple[list[Txn], list[AATxn], dict[int, AATxn], list[AATxn]]:
    """The document's rows and the bank's rows for the dates both cover, and how they pair up."""
    first, last = _reach(bank)
    dated = [t for t in st.txns if t.date and (t.credit is not None or t.debit is not None)]
    rows = [t for t in dated if first <= t.date <= last]
    claimed = [*(t.date for t in dated), *(st.period or ())]
    span = [b for b in bank if min(claimed) <= b.when <= max(claimed)] if rows else []
    return rows, span, *_pair(rows, span)


def _wrong_balances(rows: list[Txn], found: dict[int, AATxn]) -> list[tuple[Txn, float, str]]:
    """Printed balances that can't be right, each with the right one and where it comes from.

    The balances are cut into runs in which each follows from the one above. One balance in a run
    that equals the bank's proves the whole run. That way a bank may list one day's rows in
    another order or leave balances out, and a changed amount isn't repeated on every later row.
    """
    out: list[tuple[Txn, float, str]] = []
    runs: list[list[int]] = []
    expected: dict[int, float] = {}  # what the balance above makes each row's balance
    before: float | None = None
    for i, t in enumerate(rows):
        if before is not None:
            expected[i] = before + (t.credit if t.credit is not None else -t.debit)
        if before is None or (t.balance is not None and not _near(t.balance, expected[i])):
            runs.append([])
        runs[-1].append(i)
        before = t.balance if t.balance is not None else expected.get(i)
    proved = False
    for run in runs:
        both = [(rows[i], found[i].balance) for i in run if i in found
                and rows[i].balance is not None and found[i].balance is not None]
        if any(_near(t.balance, real) for t, real in both):
            proved = True
            continue
        if both:
            out.append((*both[0], "record says"))
        elif proved and rows[run[0]].balance is not None:
            out.append((rows[run[0]], expected[run[0]], "amounts make it"))
        proved = False
    return out


def compare(st: Statement, bank: list[AATxn], scan: bool = False) -> list[Finding]:
    """Every row that differs from the bank's own record, with both values shown.

    Only the dates the bank's data covers are compared.
    """
    rows, span, found, missing = _align(st, bank)
    out: list[Finding] = []

    def add(kind: str, msg: str, t: Txn | None, box=None, **ev) -> None:
        out.append(Finding(f"bank.{kind}", "bank", 1.0, msg, t.page if t else None,
                           (box or t.amount_bbox or t.row_bbox) if t else None, ev))

    page_end = {t.page: t for t in rows}
    for i, t in enumerate(rows):
        b = found.get(i)
        side = "credit" if t.credit is not None else "debit"
        shown = getattr(t, side)
        where = f"Page {t.page + 1}, line {t.line}"
        if b is None:
            add("row_unknown", f"{where}: the bank has no {side} of {format_inr(shown)} on "
                f"{t.date:%d-%m-%Y}.", t, shown=shown)
        elif round(b.amount * 100) != round(shown * 100):
            add("amount_differs",
                f"{where}: the document shows a {side} of {format_inr(shown)}, but the bank's "
                f"record says {format_inr(b.amount)}.", t, shown=shown, bank=b.amount)
        elif _reworded(t, b, scan, t is page_end[t.page]):
            add("narration_differs",
                f"{where}: the description reads '{t.narration[:60]}', but the bank's record "
                f"says '{b.narration[:60]}'.", t, t.row_bbox, shown=t.narration,
                bank=b.narration)
    for t, real, says in _wrong_balances(rows, found):
        add("balance_differs", f"Page {t.page + 1}, line {t.line}: the balance shown is "
            f"{format_inr(t.balance)}, but the bank's {says} {format_inr(real)}.", t,
            t.balance_bbox, shown=t.balance, bank=real)
    for b in missing:
        add("row_missing", f"The bank's record has a {b.side} of {format_inr(b.amount)} on "
            f"{b.when:%d-%m-%Y} that the document leaves out.", None, bank=b.amount, day=b.when)
    return out


def _maybe_misread(f: Finding, st: Statement, bank: list[AATxn],
                   broken: set[tuple[int, int]]) -> bool:
    """On a scan, could this difference be the reader's mistake instead of the document's?

    A row the reader missed is absent from our list, and a garbled date or digit leaves the
    printed balance in step with the bank's. A forged amount moves the balance, or breaks it.
    """
    if f.check_id == "bank.row_missing":
        return True
    t = next((t for t in st.txns if f.page == t.page
              and f.bbox in (t.amount_bbox, t.balance_bbox, t.row_bbox)), None)
    if t is None or (t.page, t.line) in broken:
        return False
    if f.check_id in ("bank.balance_differs", "bank.narration_differs"):
        return True
    return t.balance is not None and any(
        b.balance is not None and _near(b.balance, t.balance) for b in bank
        if t.date is None or abs((b.when - t.date).days) <= 31)


def overlap(st: Statement, bank: list[AATxn]) -> float:
    """Share of the document's rows that appear in the bank's record, for the dates it covers."""
    first, last = _reach(bank)
    ours = [_txn_key(t) for t in st.txns if t.date and first <= t.date <= last]
    theirs = {_key(b.when, b.side, b.amount) for b in bank}
    return sum(k in theirs for k in ours) / len(ours) if ours else 0.0


def _unanswered(report, bank: list[AATxn]) -> list[Finding]:
    """Evidence that stands even though every row matches, because the bank's record doesn't
    speak about the thing it points at: a painted-over name, an opening balance that doesn't fit,
    or a retyped balance in a reply without balances."""
    st = report.statement
    rows, _, found, _ = _align(st, bank)
    twin = {(t.page, t.line): found[i] for i, t in enumerate(rows) if i in found}

    def balance_compared(t: Txn) -> bool:
        b = twin.get((t.page, t.line))
        return t.balance is not None and b is not None and b.balance is not None

    def covers(box, f: Finding) -> bool:
        x, y = (f.bbox[0] + f.bbox[2]) / 2, (f.bbox[1] + f.bbox[3]) / 2
        return box is not None and box[0] - 2 <= x <= box[2] + 2 and box[1] - 1 <= y <= box[3] + 1

    def answered(f: Finding) -> bool:
        if f.layer == "provenance" or f.check_id in ABOUT_ORIGIN | ABOUT_ROWS:
            return True
        t = next((t for t in st.txns if t.page == f.page and covers(t.row_bbox, f)), None
                 ) if f.bbox else None
        b = twin.get((t.page, t.line)) if t else None
        if f.check_id in ABOUT_REFERENCES:
            return bool(b.narration) if b else t is None and all(b.narration for b in bank)
        if t is None or b is None:
            return False
        if f.check_id in WHOLE_PAGE:
            return all(balance_compared(x) for x in st.txns if x.page == f.page)
        if f.check_id == "integrity.running_balance":  # the first sum starts at the opening balance
            return t is not st.txns[0] and balance_compared(t)
        if covers(t.amount_bbox, f):
            return True
        if covers(t.balance_bbox, f):
            return balance_compared(t)
        text = str(f.evidence.get("visible") or f.evidence.get("new") or "")
        return bool(_plain(text)) and (_plain(text) in _plain(b.narration + b.reference)
                                       or parse_date([text])[0] == t.date)

    return [f for f in report.findings if not answered(f)]


def _at_least(action: Action, floor: Action) -> Action:
    return max(action, floor, key=ORDER.index)


def verify(report, bank: list[AATxn]):
    """A copy of the report with the bank's record taken into account.

    - "other account": hardly any row is shared, so the data is for another account or period.
      Nothing is concluded, but the document isn't cleared either: the right data is needed.
    - "differs": hold. If only descriptions differ, a person should read them first.
    - "partly read" (rows we saw but couldn't read) and "partly covered" (the data stops short
      of the document's dates): no difference was found, but this isn't a full match.
    - "matches": settles doubts about who made the file, because the numbers no longer depend on
      it, and every other piece of evidence the bank's rows answer.
    - "rows match": the rows match, but either some evidence is about something the bank's record
      doesn't speak about, so it stands (see `_unanswered`), or the bank words its descriptions
      too differently to compare.

    Rings are judged separately.
    """
    st = report.statement
    if st is None or not st.readable:
        return report
    if overlap(st, bank) < SAME_ACCOUNT:
        return replace(report, action=_at_least(report.action, "aa_step_up"),
                       bank_check="other account")
    found = compare(st, bank, scan=report.parsed.ocr)
    if report.parsed.ocr:
        # sums that stayed broken after the reader tried again at several zooms
        broken = {(f.page, f.evidence["line"]) for f in report.findings
                  if f.check_id == "integrity.running_balance"}
        sure = [f for f in found if not _maybe_misread(f, st, bank, broken)]
        if found and not sure:  # only rows the scan reader missed or garbled
            return replace(report, bank_check="partly read")
        found = sure
    elif st.unread_days or report.parsed.unread_pages:
        # rows we saw but couldn't read, or on a page that is only a picture, aren't missing
        # from the document, only from our list
        gone = [f for f in found if f.check_id == "bank.row_missing"
                and (report.parsed.unread_pages or f.evidence["day"] in st.unread_days)]
        if gone and len(gone) == len(found):
            return replace(report, action=_at_least(report.action, "aa_step_up"),
                           bank_check="partly read")
        found = [f for f in found if f not in gone]
    words = [f for f in found if f.check_id == "bank.narration_differs"]
    own_style = len(words) > max(3, len(st.txns) / 2)
    if own_style:  # a forger rewords a few rows; this many is how the bank writes them
        found = [f for f in found if f not in words]
    if found:
        findings = [*found, *report.findings]
        return replace(report, findings=findings, score=combine(findings), bank_check="differs",
                       action=_at_least(report.action, "manual_review") if found == words
                       else "hold")
    first, last = _reach(bank)
    if any(t.date and not first <= t.date <= last for t in st.txns):
        return replace(report, action=_at_least(report.action, "aa_step_up"),
                       bank_check="partly covered")
    if own_style:
        return replace(report, bank_check="rows match")
    action = route(combine(_unanswered(report, bank)).risk)
    return replace(report, action=action,
                   bank_check="matches" if action == "continue" else "rows match")
