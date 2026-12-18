"""Turn a Report into a summary row or a downloadable record for the reviewer."""

from __future__ import annotations

import html
import re
from typing import Any

from doctrace.pipeline import Report
from doctrace.router import EXPLAIN, LABELS

MIN_SEVERITY = 0.2  # below this a finding is informational, not a reason


def status(rep: Report) -> str:
    """The action to show, or why the file could not be checked."""
    if not rep.parsed.ok:
        return "locked" if rep.parsed.needs_password else "unreadable"
    if not rep.parsed.has_text:
        return "no_text"
    return rep.action


STATUS_LABELS = {
    **LABELS,
    "locked": "Locked: password needed",
    "unreadable": "Can't be opened",
    "no_text": "Not checked: scanned image",
}


UNCHECKED = ("locked", "unreadable", "no_text")
FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


def markdown_safe(text: str) -> str:
    """Text read from a document, shown as plain words: no HTML, no bold, links or maths."""
    return re.sub(r"([\\`*_\[\]$~])", r"\\\1", html.escape(str(text), quote=False))


def csv_safe(value: Any) -> Any:
    """A spreadsheet runs a cell that starts with = + - @ as a formula. Make it plain text."""
    if isinstance(value, str) and value.startswith(FORMULA_START) and value != "-":
        return "'" + value
    return value


def to_csv_bytes(df: Any) -> bytes:
    """A table as a CSV that is safe to open in a spreadsheet. The byte-order mark lets Excel
    read the rupee sign and icons as UTF-8."""
    return df.map(csv_safe).to_csv(index=False).encode("utf-8-sig")


def statement_for(payslip: Report, statements: list[Report]) -> Report | None:
    """The uploaded statement a payslip belongs to: the one that received its net pay, or the
    first one when none did (the payslip check then reports the mismatch)."""
    if not statements:
        return None
    net = payslip.payslip.values.get("net") if payslip.payslip else None
    if net is not None:
        for s in statements:
            if s.statement and any(t.credit is not None and abs(t.credit - net) <= 1
                                   for t in s.statement.txns):
                return s
    return statements[0]


def reasons(rep: Report) -> list[str]:
    if rep.score is None:
        return []
    return [f.message for f, _ in rep.score.reasons if f.severity >= MIN_SEVERITY]


def summary_row(rep: Report, bank_names: dict[str, str] | None = None) -> dict[str, Any]:
    bank = (bank_names or {}).get(rep.bank or "", rep.bank or "")
    why = reasons(rep)
    return {
        "File": rep.name,
        "Type": {"statement": "Bank statement", "payslip": "Payslip"}.get(rep.kind, "-"),
        "Bank": bank or ("not recognised" if rep.kind == "statement" else "-"),
        "Pages": rep.parsed.page_count or None,
        "Suggested action": STATUS_LABELS[status(rep)],
        "Risk": None if status(rep) in UNCHECKED else round(rep.risk, 2),
        "Main reason": why[0] if why else "",
    }


def to_record(rep: Report, bank_names: dict[str, str] | None = None) -> dict[str, Any]:
    """Everything the reviewer saw, for the case file. Contains document details."""
    st = status(rep)
    return {
        "file": rep.name,
        "type": rep.kind,
        "bank": (bank_names or {}).get(rep.bank or "", rep.bank),
        "pages": rep.parsed.page_count,
        "suggested_action": STATUS_LABELS[st],
        "what_it_means": EXPLAIN.get(st, ""),
        "risk": round(rep.risk, 3),
        "seconds": rep.seconds,
        "findings": [
            {"check": f.check_id, "layer": f.layer, "severity": f.severity,
             "message": f.message, "page": None if f.page is None else f.page + 1,
             "adds_to_risk": round(share, 3)}
            for f, share in (rep.score.reasons if rep.score else [])
        ],
        "forgery_dna": sorted(rep.dna),
        "note": "Suggested action only. A reviewer decides; nothing is rejected automatically.",
    }
