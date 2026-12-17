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
from dataclasses import dataclass, replace
from datetime import date, datetime
from difflib import SequenceMatcher
from typing import Any

from doctrace.finding import Finding
from doctrace.money import format_inr
from doctrace.parse.statement import Statement, Txn

SAME_ACCOUNT = 0.2  # fewer shared rows than this: the data is for another account or period


@dataclass(frozen=True)
class AATxn:
    when: date
    side: str  # "debit" or "credit"
    amount: float
    balance: float | None
    narration: str = ""


def load(source: str | bytes | dict[str, Any]) -> list[AATxn]:
    """Read AA deposit transactions from JSON. Raises ValueError if it isn't AA data."""
    try:
        raw = source if isinstance(source, dict) else json.loads(source)
        node = raw.get("Account", raw)
        rows = node["Transactions"]["Transaction"]
        out = []
        for r in rows:
            r = {k.lstrip("_@"): v for k, v in r.items()}
            side = {"CREDIT": "credit", "DEBIT": "debit"}[str(r["type"]).upper()]
            bal = r.get("currentBalance")
            out.append(AATxn(datetime.fromisoformat(str(r["valueDate"])[:10]).date(), side,
                             round(float(r["amount"]), 2),
                             None if bal in (None, "") else round(float(bal), 2),
                             str(r.get("narration", ""))))
    except (KeyError, TypeError, AttributeError, ValueError) as exc:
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
    return {"Account": {"type": "deposit", "maskedAccNumber": masked_account,
                        "simulated": True, "Transactions": {"Transaction": rows}}}


def _key(when: date, side: str, amount: float) -> tuple[str, str, int]:
    return when.isoformat(), side, round(amount * 100)


def _txn_key(t: Txn) -> tuple[str, str, int]:
    side = "credit" if t.credit is not None else "debit"
    return _key(t.date or date.min, side, getattr(t, side) or 0.0)


def compare(st: Statement, bank: list[AATxn]) -> list[Finding]:
    """Every row that differs from the bank's own record, with both values shown."""
    rows = [t for t in st.txns if t.date and (t.credit is not None or t.debit is not None)]
    if not rows:
        return []
    start, end = min(t.date for t in rows), max(t.date for t in rows)
    span = [b for b in bank if start <= b.when <= end]
    ours = [_txn_key(t) for t in rows]
    theirs = [_key(b.when, b.side, b.amount) for b in span]
    out: list[Finding] = []

    def add(kind: str, msg: str, t: Txn | None, **ev) -> None:
        out.append(Finding(f"bank.{kind}", "bank", 1.0, msg, t.page if t else None,
                           (t.amount_bbox or t.row_bbox) if t else None, ev))

    for op, a0, a1, b0, b1 in SequenceMatcher(None, ours, theirs, autojunk=False).get_opcodes():
        if op == "equal":
            continue
        mine, real = rows[a0:a1], span[b0:b1]
        for t in mine:
            side = "credit" if t.credit is not None else "debit"
            shown = getattr(t, side)
            # the bank's version of the same row: same day and direction, different amount
            twin = next((b for b in real if b.when == t.date and b.side == side), None)
            where = f"Page {t.page + 1}, line {t.line}"
            if twin:
                real.remove(twin)
                add("amount_differs",
                    f"{where}: the document shows a {side} of {format_inr(shown)}, but the bank's "
                    f"record says {format_inr(twin.amount)}.", t, shown=shown, bank=twin.amount)
            else:
                add("row_unknown", f"{where}: the bank has no {side} of {format_inr(shown)} on "
                    f"{t.date:%d-%m-%Y}.", t, shown=shown)
        for b in real:
            add("row_missing", f"The bank's record has a {b.side} of {format_inr(b.amount)} on "
                f"{b.when:%d-%m-%Y} that the document leaves out.", None, bank=b.amount)
    if not out:
        last = next((t.balance for t in reversed(rows) if t.balance is not None), None)
        real_last = next((b.balance for b in reversed(span) if b.balance is not None), None)
        if last is not None and real_last is not None and abs(last - real_last) > 0.011:
            add("balance_differs", f"The document ends on a balance of {format_inr(last)}; the "
                f"bank's record says {format_inr(real_last)}.", None, shown=last, bank=real_last)
    return out


def _maybe_misread(f: Finding, st: Statement, bank: list[AATxn],
                   broken: set[tuple[int, int]]) -> bool:
    """On a scan, could this difference be the reader's mistake instead of the document's?

    A row the reader missed is absent from our list, and a garbled date or digit leaves the
    printed balance in step with the bank's. A forged amount moves the balance, or breaks it.
    """
    if f.check_id in ("bank.row_missing", "bank.balance_differs"):
        return True
    t = next((t for t in st.txns if f.page == t.page and f.bbox in (t.amount_bbox, t.row_bbox)),
             None)
    if t is not None and (t.page, t.line) in broken:
        return False
    return t is not None and t.balance is not None and any(
        b.balance is not None and abs(b.balance - t.balance) <= 0.011 for b in bank
        if t.date is None or abs((b.when - t.date).days) <= 31)


def overlap(st: Statement, bank: list[AATxn]) -> float:
    """Share of the document's rows that appear in the bank's record."""
    ours = [_txn_key(t) for t in st.txns if t.date]
    theirs = {_key(b.when, b.side, b.amount) for b in bank}
    return sum(k in theirs for k in ours) / len(ours) if ours else 0.0


def verify(report, bank: list[AATxn]):
    """A copy of the report with the bank's record taken into account.

    If hardly any row is shared, the data is for another account: nothing is concluded.
    A mismatch means hold. A full match settles doubts about the file itself, because the
    numbers no longer depend on the document. Rings are judged separately.
    """
    from doctrace.score.combiner import combine

    st = report.statement
    if st is None or not st.readable:
        return report
    if overlap(st, bank) < SAME_ACCOUNT:
        return replace(report, bank_check="other account")
    found = compare(st, bank)
    if report.parsed.ocr:
        # sums that stayed broken after the reader tried again at several zooms
        broken = {(f.page, f.evidence["line"]) for f in report.findings
                  if f.check_id == "integrity.running_balance"}
        sure = [f for f in found if not _maybe_misread(f, st, bank, broken)]
        if found and not sure:  # only rows the scan reader missed or garbled
            return replace(report, bank_check="partly read")
        found = sure
    if found:
        findings = [*found, *report.findings]
        return replace(report, findings=findings, score=combine(findings), action="hold",
                       bank_check="differs")
    return replace(report, action="continue", bank_check="matches")
