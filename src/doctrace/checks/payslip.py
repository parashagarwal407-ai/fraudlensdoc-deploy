"""Payslip rules: the arithmetic, statutory deductions, and the match with the bank statement."""

from __future__ import annotations

import logging
from collections.abc import Iterable
from datetime import date, timedelta
from itertools import combinations

from doctrace.finding import Finding
from doctrace.money import format_inr
from doctrace.parse.payslip import DEDUCTIONS, EARNINGS, Payslip
from doctrace.parse.statement import Statement

log = logging.getLogger(__name__)
PF_RATE, PF_CAP = 0.12, 1800.0
# The Constitution caps professional tax at Rs 2,500 a year. Some states collect it every half
# year or once a year, so a single slip can carry well over a month's share.
PT_MAX = 2500.0
PAY_DELAY = timedelta(days=10)  # a month's pay arrives by about the 10th of the next


def _f(ps: Payslip, key: str, sev: float, msg: str, **ev) -> Finding:
    page, bbox = ps.boxes.get(key, (None, None))
    return Finding(f"integrity.payslip_{key}", "integrity", sev, msg, page, bbox, ev)


def _made_of(amount: float, lines: Iterable[float], slack: float = 1) -> bool:
    """Is this amount the sum of some of these lines (or zero)? Slips have lines we can't
    name, such as a medical allowance, an insurance premium or a loan."""
    lines = [x for x in lines if x][:12]
    return any(abs(amount - sum(some)) <= slack
               for n in range(len(lines) + 1) for some in combinations(lines, n))


def arithmetic(ps: Payslip, v: dict[str, float]) -> list[Finding]:
    out = []
    earn = sum(v.get(k, 0) for k in EARNINGS)
    if not _made_of(v["gross"] - earn, ps.others):
        out.append(_f(ps, "gross", 0.85,
                      f"Gross earnings {format_inr(v['gross'])} don't equal the sum of the "
                      f"earnings lines {format_inr(earn)}.", shown=v["gross"], expected=earn))
    ded = sum(v.get(k, 0) for k in DEDUCTIONS)
    if "total_deductions" in v and not _made_of(v["total_deductions"] - ded, ps.others):
        out.append(_f(ps, "total_deductions", 0.8,
                      f"Total deductions {format_inr(v['total_deductions'])} don't equal the sum "
                      f"of the deduction lines {format_inr(ded)}.",
                      shown=v["total_deductions"], expected=ded))
    total_ded = v.get("total_deductions", ded)
    over = v["net"] - (v["gross"] - total_ded)  # above: repaid expenses; below: a loan or advance
    if not _made_of(abs(over), ps.others):
        out.append(_f(ps, "net", 0.9,
                      f"Net pay {format_inr(v['net'])} doesn't equal gross "
                      f"{format_inr(v['gross'])} minus deductions {format_inr(total_ded)}.",
                      shown=v["net"], expected=v["gross"] - total_ded))
    return out


def statutory(ps: Payslip, v: dict[str, float]) -> list[Finding]:
    out = []
    if "basic" in v and "pf" in v and v["pf"] > 0:
        full, capped = round(v["basic"] * PF_RATE), PF_CAP
        # dearness allowance counts as pay for PF, and so can allowances paid to everyone
        more = [v.get(k, 0) * PF_RATE for k in ("da", "special", "conveyance")]
        if not _made_of(v["pf"] - v["basic"] * PF_RATE, more, 2) and abs(v["pf"] - capped) > 2:
            out.append(_f(ps, "pf", 0.6,
                          f"Provident Fund {format_inr(v['pf'])} is neither 12% of basic pay "
                          f"({format_inr(full)}), with or without the allowances, nor the usual "
                          f"{format_inr(capped)} cap.", shown=v["pf"], basic=v["basic"]))
    if v.get("pt", 0) > PT_MAX:
        out.append(_f(ps, "pt", 0.6,
                      f"Professional tax {format_inr(v['pt'])} is above the legal maximum for a "
                      f"whole year, {format_inr(PT_MAX)}.", shown=v["pt"]))
    return out


def _pay_window(month: date) -> tuple[date, date]:
    """When the pay for a month can arrive: from its first day to early in the next month."""
    return month, (month + timedelta(days=31)).replace(day=1) - timedelta(days=1) + PAY_DELAY


def matches_statement(ps: Payslip, v: dict[str, float], st: Statement) -> list[Finding]:
    """The net pay should arrive in the bank account as a salary credit."""
    if not st.readable or "net" not in v:
        return []
    net = v["net"]
    credits = [t for t in st.txns if t.credit is not None]
    if any(abs(t.credit - net) <= 1 for t in credits):
        return []
    month, days = ps.pay_month(), [t.date for t in st.txns if t.date]
    late = ""
    if month and days:
        first, last = _pay_window(month)
        if max(days) < first or min(days) > last:
            log.info("payslip: the statement doesn't cover the payslip's month, match skipped")
            return []
        if max(days) < last:
            late = " It may have been paid after the statement ends."
    salary = [t for t in credits if "salary" in t.narration.lower()]
    seen = ", ".join(format_inr(t.credit) for t in salary[:3]) or "none"
    return [_f(ps, "net", 0.4 if late else 0.8,
               f"The payslip's net pay {format_inr(net)} never arrives in the bank statement. "
               f"Salary credits in the statement: {seen}.{late}", net=net,
               salary_credits=[t.credit for t in salary])]


def run(ps: Payslip, st: Statement | None = None) -> list[Finding]:
    if not ps.readable:
        log.info("payslip: gross or net pay not found, check skipped")
        return []
    # if any column of the slip adds up, that is the column its net pay came from
    v = min(ps.readings(), key=lambda v: len(arithmetic(ps, v)))
    out = arithmetic(ps, v) + statutory(ps, v)
    if st is not None:
        out += matches_statement(ps, v, st)
    return out
