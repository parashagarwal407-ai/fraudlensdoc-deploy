"""Salary pattern: read the salary credits and spot a month that doesn't fit.

This looks at meaning, not at the file, so it also works on scans and on edits that leave
no technical trace. Bonuses are normal, so an odd month is a question, never proof.
"""

from __future__ import annotations

import re
import statistics
from dataclasses import dataclass

from doctrace.finding import Finding
from doctrace.money import format_inr
from doctrace.parse.statement import Statement, Txn

SALARY = re.compile(r"\bSALAR|\bSAL\b|PAYROLL", re.IGNORECASE)
JUMP = 1.4  # a month this many times the usual salary is worth asking about


@dataclass
class Income:
    credits: list[Txn]
    usual: float | None
    odd: list[Txn]


def read(st: Statement) -> Income:
    rows = [t for t in st.txns if t.credit and SALARY.search(t.narration)]
    if len(rows) < 2:
        return Income(rows, rows[0].credit if rows else None, [])
    usual = statistics.median_low([t.credit for t in rows])
    return Income(rows, usual, [t for t in rows if t.credit >= JUMP * usual])


def run(st: Statement) -> list[Finding]:
    inc = read(st)
    if not inc.odd:
        return []
    t = inc.odd[0]
    return [Finding(
        "integrity.income_jump", "integrity", 0.4,
        f"Page {t.page + 1}, line {t.line}: this salary credit of {format_inr(t.credit)} is "
        f"{t.credit / inc.usual:.1f} times the usual {format_inr(inc.usual)}. It may be a bonus; "
        "ask for that month's payslip.", t.page, t.amount_bbox or t.row_bbox,
        {"line": t.line, "credit": t.credit, "usual": inc.usual})]
