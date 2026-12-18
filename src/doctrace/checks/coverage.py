"""Was there anything we couldn't read?

The other checks stay silent about what they can't read, and silence must not look like a clean
result. This never accuses: it only asks for the bank's own record, or for a person to look.
"""

from __future__ import annotations

import re

from doctrace.finding import Finding
from doctrace.money import parse_amount
from doctrace.parse.payslip import Payslip
from doctrace.parse.pdf import ParsedDoc, rows
from doctrace.parse.statement import Statement

DOUBT = 0.28  # enough for an Account Aggregator step-up, too little to count as a forgery trace
NOTHING_HAPPENED = re.compile(r"\bno\s+(transactions?|entries|records?|activity)\b", re.IGNORECASE)
ASK = "Compare it with the page yourself, or ask for the bank's own record."


def _doubt(message: str, page: int | None = None, bbox=None, **evidence) -> Finding:
    return Finding("integrity.not_read", "integrity", DOUBT, message, page, bbox, evidence)


def _quiet(pd: ParsedDoc, st: Statement) -> bool:
    """Is this short because little happened in the account, not because we missed rows?"""
    if st.opening_balance is not None and st.closing_balance is not None:
        moved = sum((t.credit or 0) - (t.debit or 0) for t in st.txns)
        if abs(st.opening_balance + moved - st.closing_balance) <= 0.011:
            return True
    if not st.txns:
        return bool(NOTHING_HAPPENED.search(pd.text()))
    # an amount and a balance side by side is what a transaction looks like
    alike = sum(sum(parse_amount(w.text) is not None for w in row) >= 2
                for words in pd.words for row in rows(words))
    return alike <= len(st.txns)


def statement(pd: ParsedDoc, st: Statement) -> list[Finding]:
    if not st.readable and not _quiet(pd, st):
        some = f"Only {len(st.txns)} transaction(s)" if st.txns else "No transactions"
        return [_doubt(f"{some} could be read from this file, so its amounts and balances weren't "
                       f"checked. It may use a layout we don't know, or not be a bank statement. "
                       f"{ASK}")]
    out = []
    for page in _pages_missed(pd, st):
        out.append(_doubt(f"Page {page + 1} is a picture or is damaged, so nothing on it was "
                          f"checked. {ASK}", page))
    if st.unread:
        page, bbox, when = st.unread[0]
        more = f" and {len(st.unread) - 1} more" if len(st.unread) > 1 else ""
        out.append(_doubt(f"Page {page + 1}: a row under {when:%d-%m-%Y}{more} has no date of its "
                          "own and doesn't fit the balance above it, so it couldn't be checked. "
                          f"{ASK}", page, bbox, rows=len(st.unread)))
    return out


def _pages_missed(pd: ParsedDoc, st: Statement) -> list[int]:
    """Pages we couldn't read that may hold transactions. A picture before the opening balance or
    after a closing balance that fits is a cover or an advertisement."""
    if not st.txns:
        return []
    first, last = min(t.page for t in st.txns), max(t.page for t in st.txns)
    ends = [t.balance for t in st.txns if t.balance is not None][-1:]
    complete = bool(ends) and st.closing_balance is not None \
        and abs(st.closing_balance - ends[0]) <= 0.011
    return [p for p in sorted(pd.unread_pages)
            if not (p < first and st.opening_balance is not None) and not (p > last and complete)]


def payslip(ps: Payslip) -> list[Finding]:
    if ps.readable:
        return []
    return [_doubt("The gross or net pay couldn't be read from this payslip, so its sums weren't "
                   "checked. Add them up yourself, or ask for the employer's original PDF.")]
