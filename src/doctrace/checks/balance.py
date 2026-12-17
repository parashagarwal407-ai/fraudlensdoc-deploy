"""Running balance: each balance must equal the previous balance minus debits plus credits."""

from __future__ import annotations

import logging

from doctrace.finding import Finding
from doctrace.money import format_inr
from doctrace.parse.statement import Statement

log = logging.getLogger(__name__)
TOLERANCE = 0.011
# A forger changes one or two amounts. Many breaks mean we misread the table layout,
# so we report nothing rather than accuse a genuine statement.
MAX_BREAKS = 3


def run(st: Statement) -> list[Finding]:
    if not st.readable:
        log.info("running balance: transaction table not readable, check skipped")
        return []
    breaks = []
    prev = st.opening_balance
    for t in st.txns:
        if t.balance is None:  # no balance printed (or read) here: carry this row's amount on
            if prev is not None:
                prev = round(prev - (t.debit or 0) + (t.credit or 0), 2)
            continue
        if prev is not None and not t.gap_before and (t.debit is not None or t.credit is not None):
            expected = round(prev - (t.debit or 0) + (t.credit or 0), 2)
            if abs(expected - t.balance) > TOLERANCE:
                breaks.append((t, prev, expected))
        prev = t.balance
    if len(breaks) > MAX_BREAKS:
        log.info("running balance: %d breaks in %d rows, layout probably misread; skipped",
                 len(breaks), len(st.txns))
        return []
    out = []
    for t, prev, expected in breaks:
        kind, amount = ("credit", t.credit) if t.credit is not None else ("debit", t.debit)
        sign = "plus" if kind == "credit" else "minus"
        out.append(Finding(
            "integrity.running_balance", "integrity", 0.9,
            f"Page {t.page + 1}, line {t.line}: the balance {format_inr(t.balance)} doesn't "
            f"equal the previous balance {format_inr(prev)} {sign} this {kind} "
            f"{format_inr(amount)}. It should be {format_inr(expected)}.",
            t.page, t.balance_bbox,
            {"line": t.line, "previous": prev, kind: amount, "shown": t.balance,
             "expected": expected}))
    last = next((t.balance for t in reversed(st.txns) if t.balance is not None), None)
    if st.closing_balance is not None and last is not None and \
            abs(st.closing_balance - last) > TOLERANCE:
        out.append(Finding(
            "integrity.closing_balance", "integrity", 0.6,
            f"The closing balance {format_inr(st.closing_balance)} doesn't match the last "
            f"transaction's balance {format_inr(last)}.",
            evidence={"closing": st.closing_balance, "last": last}))
    return out
