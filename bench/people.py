"""Fictional account holders, employers, transactions and payslips."""

from __future__ import annotations

import random
from dataclasses import dataclass
from datetime import date, timedelta

import pymupdf

from bench.banks import Account, BankProfile, Row, ifsc_for
from doctrace.money import group_indian

FIRST = ["Aarav", "Diya", "Kabir", "Meera", "Rohan", "Ananya", "Vikram", "Isha", "Arjun", "Nisha",
         "Kiran", "Pooja", "Sameer", "Tara", "Neel", "Riya", "Farhan", "Lakshmi", "Dev", "Sana"]
LAST = ["Sharma", "Iyer", "Khan", "Patil", "Reddy", "Das", "Menon", "Joshi", "Gill", "Nair",
        "Kulkarni", "Bose", "Shetty", "Varma", "Pillai", "Chawla", "Rao", "Mehta", "Sen", "Gupta"]
CITIES = ["Pune", "Nashik", "Mysuru", "Indore", "Kochi", "Nagpur", "Surat", "Vadodara"]
MERCHANTS = ["FRESHKART", "QUICKMART", "CITYFUEL", "BOOKNOOK", "MEDPLUS CARE", "CHAI POINT",
             "METRO RAIL", "POWER BILL", "MOBILE RECHARGE", "CAFE ARABICA"]
LENDERS = ["SURYA FINSERV", "INDUS HOME LOANS", "NAVA CREDIT"]

# employer name, PF capped at Rs 1,800?, professional tax per month
EMPLOYERS = [
    ("Aranya Tech Pvt Ltd", True, 200), ("Godavari Textiles Ltd", False, 200),
    ("Pinnacle Logistics LLP", True, 0), ("Sarovar Hospitality Pvt Ltd", False, 175),
    ("Vindhya Pharma Ltd", True, 200), ("Kesari Retail Pvt Ltd", False, 150),
    ("Tungabhadra Infra Ltd", True, 200), ("Nilgiri Software Pvt Ltd", False, 0),
]
PAYROLL_PRODUCER = "Zenith Payroll 5.4"


@dataclass
class Person:
    pid: str
    name: str
    employer: tuple[str, bool, int]
    basic: float
    hra: float
    special: float
    conveyance: float

    def salary(self) -> dict[str, float]:
        gross = self.basic + self.hra + self.special + self.conveyance
        _, capped, pt = self.employer
        pf = min(round(self.basic * 0.12), 1800) if capped else round(self.basic * 0.12)
        tds = round(max(0.0, gross - 50000) * 0.1)
        ded = pf + pt + tds
        return {"basic": self.basic, "hra": self.hra, "special": self.special,
                "conveyance": self.conveyance, "gross": gross, "pf": pf, "pt": pt, "tds": tds,
                "total_deductions": ded, "net": gross - ded}


def make_person(rng: random.Random, pid: str) -> Person:
    basic = float(rng.randrange(12000, 60000, 500))
    return Person(pid, f"{rng.choice(FIRST)} {rng.choice(LAST)}", rng.choice(EMPLOYERS), basic,
                  round(basic * 0.4), float(rng.randrange(2000, 20000, 250)), 1600.0)


def _ref(rng: random.Random, n: int) -> str:
    return "".join(str(rng.randint(0, 9)) for _ in range(n))


def _rrn(raw: str, day: date, dated: bool) -> str:
    """A UPI/IMPS reference. Genuine ones often start with the date (last digit of the year,
    then the day of the year); the rest are running numbers, as since 2024 in real life."""
    if not dated or len(raw) != 12 or int(raw[4]) >= 6:
        return raw
    return f"{day.year % 10}{day.timetuple().tm_yday:03d}{raw[4:]}"


def make_account(rng: random.Random, bank: BankProfile, person: Person, start: date,
                 months: int = 3, sloppy_refs: bool = False, dated_refs: bool = True) -> Account:
    """Three months of plausible transactions; salary credit equals the payslip's net pay.

    `dated_refs=False` is a forger who doesn't know that references contain dates.
    """
    acct = Account(
        holder=person.name.upper(), number=f"9{_ref(rng, 11)}", ifsc=ifsc_for(bank, rng),
        branch=f"{rng.choice(CITIES)} Main", start=start,
        end=(start.replace(day=1) + timedelta(days=31 * months)).replace(day=1) - timedelta(days=1),
        opening=float(rng.randrange(8000, 150000, 50)),
    )
    ref_len = 10 if sloppy_refs else 12
    events: list[tuple[date, str, str, float | None, float | None]] = []
    net = person.salary()["net"]
    employer = person.employer[0].upper()
    for m in range(months):
        month_start = (start.replace(day=1) + timedelta(days=31 * m)).replace(day=1)
        sender, digits = rng.choice(["XKNB", "XSHB", "XNFB"]), _ref(rng, 11 if not sloppy_refs
                                                                    else 9)
        payday = month_start + timedelta(days=rng.randint(0, 2))
        stamp = f"5{payday:%Y%m%d}{digits[-8:]}" if dated_refs and not sloppy_refs else digits
        utr = f"{sender}N{stamp}"
        events.append((payday, f"NEFT/{utr}/{employer[:11]}/SALARY", utr[-8:], None, net))
        events.append((month_start + timedelta(days=rng.randint(3, 6)),
                       f"ACH/DR/{rng.choice(LENDERS)}/EMI", _ref(rng, 6),
                       float(rng.randrange(3000, 15000, 100)), None))
        for _ in range(rng.randint(14, 22)):
            day = month_start + timedelta(days=rng.randint(0, 27))
            kind = rng.random()
            if kind < 0.62:
                ref = _rrn(_ref(rng, ref_len), day, dated_refs)
                merchant = rng.choice(MERCHANTS)
                events.append((day, f"UPI/DR/{ref}/{merchant}/{merchant[:4].lower()}@xpay",
                               ref[-6:], float(rng.randrange(40, 4000)) + rng.choice([0, .5]),
                               None))
            elif kind < 0.72:
                ref = _rrn(_ref(rng, ref_len), day, dated_refs)
                events.append((day, f"UPI/CR/{ref}/{rng.choice(FIRST).upper()}/friend@xpay",
                               ref[-6:], None, float(rng.randrange(100, 5000))))
            elif kind < 0.82:
                events.append((day, f"ATM WDL/XATM{_ref(rng, 4)}/{rng.choice(CITIES).upper()}",
                               _ref(rng, 6), float(rng.randrange(500, 10000, 500)), None))
            elif kind < 0.92:
                events.append((day, f"POS/{rng.choice(MERCHANTS)}/{rng.choice(CITIES).upper()}",
                               _ref(rng, 6), float(rng.randrange(150, 6000)), None))
            else:
                ref = _rrn(_ref(rng, ref_len), day, dated_refs)
                events.append((day, f"IMPS/P2A/{ref}/{rng.choice(FIRST).upper()}", ref[-6:],
                               float(rng.randrange(500, 8000)), None))
    events.sort(key=lambda e: e[0])
    balance = acct.opening
    for when, narration, ref, debit, credit in events:
        if debit is not None and balance - debit < 500:
            continue  # keep the account from going negative
        balance = round(balance - (debit or 0) + (credit or 0), 2)
        acct.rows.append(Row(when, narration, ref, debit, credit, balance))
    return acct


def render_payslip(person: Person, month: date, path, values: dict[str, float] | None = None,
                   producer: str = PAYROLL_PRODUCER) -> None:
    v = values or person.salary()
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    font, bold, size = "helv", "hebo", 9

    def right(x, y, text, f=font):
        page.insert_text((x - pymupdf.get_text_length(text, fontname=f, fontsize=size), y), text,
                         fontname=f, fontsize=size)

    employer = person.employer[0]
    page.insert_text((40, 60), employer, fontname=bold, fontsize=14)
    page.insert_text((40, 74), "Fictional employer for software testing.", fontname=font,
                     fontsize=7)
    page.insert_text((40, 100), "PAYSLIP", fontname=bold, fontsize=12)
    lines = [f"Employer : {employer}", f"Employee : {person.name}",
             f"Employee ID : {person.pid}", f"Pay Period : {month.strftime('%B %Y')}"]
    y = 122
    for line in lines:
        page.insert_text((40, y), line, fontname=font, fontsize=size)
        y += 14
    y += 10
    page.insert_text((40, y), "Earnings", fontname=bold, fontsize=size)
    page.insert_text((310, y), "Deductions", fontname=bold, fontsize=size)
    y += 16
    earnings = [("Basic", "basic"), ("HRA", "hra"), ("Special Allowance", "special"),
                ("Conveyance", "conveyance")]
    deductions = [("Provident Fund", "pf"), ("Professional Tax", "pt"), ("TDS", "tds")]
    for i in range(max(len(earnings), len(deductions))):
        if i < len(earnings):
            page.insert_text((40, y), earnings[i][0], fontname=font, fontsize=size)
            right(270, y, group_indian(v[earnings[i][1]]))
        if i < len(deductions):
            page.insert_text((310, y), deductions[i][0], fontname=font, fontsize=size)
            right(550, y, group_indian(v[deductions[i][1]]))
        y += 14
    y += 6
    page.draw_line((40, y - 10), (555, y - 10), width=0.6)
    page.insert_text((40, y), "Gross Earnings", fontname=bold, fontsize=size)
    right(270, y, group_indian(v["gross"]), bold)
    page.insert_text((310, y), "Total Deductions", fontname=bold, fontsize=size)
    right(550, y, group_indian(v["total_deductions"]), bold)
    y += 22
    page.insert_text((40, y), "Net Pay", fontname=bold, fontsize=11)
    right(270, y, group_indian(v["net"]), bold)
    stamp = month.strftime("D:%Y%m28100000+05'30'")
    doc.set_metadata({"producer": producer, "creator": "Zenith Payroll",
                      "creationDate": stamp, "modDate": stamp})
    doc.save(str(path), garbage=3, deflate=True)
    doc.close()
