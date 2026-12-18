"""Read label/amount pairs from a payslip (Basic, HRA, PF, Net Pay ...)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date

from doctrace.money import parse_amount
from doctrace.parse.pdf import ParsedDoc, Rect, rows
from doctrace.parse.statement import MONTHS

# canonical field -> label patterns (lower case; a scan reader can drop the spaces)
FIELDS = {
    "basic": r"^basic",
    "da": r"^(da\b|dearness)",
    "hra": r"^(hra|house\s*rent)",
    "special": r"^special",
    "conveyance": r"^conveyance",
    "gross": r"^(gross(?!\s*ded)|total\s*earnings?)",
    "pf": r"^(pf|provident|epf)",
    "pt": r"^(professional\s*tax|prof\.?\s*tax|pt\b)",
    "tds": r"^(tds|income\s*tax)",
    "total_deductions": r"^(total|gross)\s*deductions?",
    "net": r"^(net\s*(pay|salary|take)|take\s*home)",
}
PAYSLIP = re.compile(r"\b(pay|salary)\s*slip")
NET = re.compile(r"\bnet\s*(pay|salary|take)(?![a-z])|\btake\s*home")
MONTH = re.compile(r"\b([a-z]{3})[a-z]*[\s,.'-]*((?:20)?\d{2})\b")
EARNINGS = ("basic", "da", "hra", "special", "conveyance")
DEDUCTIONS = ("pf", "pt", "tds")


@dataclass
class Payslip:
    values: dict[str, float] = field(default_factory=dict)
    others: list[float] = field(default_factory=list)  # lines we have no name for (LTA, ESI ...)
    columns: dict[str, list[float]] = field(default_factory=dict)  # every amount after a label
    boxes: dict[str, tuple[int, Rect]] = field(default_factory=dict)
    employer: str = ""
    month: str = ""

    @property
    def readable(self) -> bool:
        return {"gross", "net"} <= self.values.keys()

    def readings(self) -> list[dict[str, float]]:
        """The same slip read column by column: some print the full rate and the earned amount
        side by side, or a total for the year."""
        widest = max((len(v) for v in self.columns.values()), default=1)
        return [{k: v[min(i, len(v) - 1)] for k, v in self.columns.items()}
                for i in range(widest)]

    def pay_month(self) -> date | None:
        """The first day of the month this slip is for."""
        for name, year in MONTH.findall(self.month.lower()):
            if name in MONTHS:
                return date(int(year) + (2000 if len(year) == 2 else 0), MONTHS[name], 1)
        return None


def is_payslip(pd: ParsedDoc) -> bool:
    t = pd.text().lower()
    return bool(PAYSLIP.search(t) and NET.search(t))


def parse_payslip(pd: ParsedDoc) -> Payslip:
    ps = Payslip()
    for p, words in enumerate(pd.words):
        for row in rows(words):
            text = " ".join(w.text for w in row)
            low = text.lower()
            if low.startswith("employer"):
                ps.employer = text.split(":", 1)[-1].strip()
            if low.startswith("pay period") or low.startswith("month"):
                ps.month = text.split(":", 1)[-1].strip()
            elif not ps.month and PAYSLIP.search(low) and MONTH.search(low):
                ps.month = text  # 'Payslip for the month of July 2026'
            # a row may hold two label/amount pairs (earnings | deductions side by side)
            label: list[str] = []
            last = None  # the field whose amounts are being read
            for w in row:
                value = parse_amount(w.text)
                if value is None:
                    label.append(w.text)
                    continue
                name = " ".join(label).lower().strip(" :")
                label = []
                if not name:  # another column of the same line
                    if last:
                        ps.columns[last].append(value)
                    continue
                key = next((k for k, pat in FIELDS.items() if re.search(pat, name)), None)
                last = key if key and key not in ps.values else None
                if last:
                    ps.values[key] = value
                    ps.columns[key] = [value]
                    ps.boxes[key] = (p, w.bbox)
                elif key is None:
                    ps.others.append(value)
    return ps
