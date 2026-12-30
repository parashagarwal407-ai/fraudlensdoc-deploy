"""Rupee amounts: parsing statement text and showing amounts with Indian grouping."""

from __future__ import annotations

import re

INDIAN = re.compile(r"^\d{1,2}(,\d{2})*,\d{3}\.\d{2}$")
WESTERN = re.compile(r"^\d{1,3}(,\d{3})+\.\d{2}$")
PLAIN = re.compile(r"^\d+\.\d{1,2}$")  # some banks drop a trailing zero
WHOLE = re.compile(r"^(\d{1,7}|\d{1,3}(,\d{3})+|\d{1,2}(,\d{2})*,\d{3})$")
_SUFFIX = re.compile(r"(Cr|Dr|CR|DR)$")


def parse_amount(text: str, whole: bool = False) -> float | None:
    """Return the value of an amount like 1,23,456.00, 2500.5 or -310.00, else None."""
    t = text.strip().replace("₹", "").replace("Rs.", "")
    t = _SUFFIX.sub("", t).strip()
    sign = -1.0 if t.startswith("-") else 1.0  # an overdrawn balance
    t = t.lstrip("-")
    if not (INDIAN.match(t) or WESTERN.match(t) or PLAIN.match(t) or whole and WHOLE.match(t)):
        return None
    return sign * float(t.replace(",", ""))


def grouping_style(text: str) -> str | None:
    """'indian', 'western', 'plain' or None. Short amounts like 12,345.00 count as both."""
    t = _SUFFIX.sub("", text.strip().replace("₹", "")).strip()
    if PLAIN.match(t):
        return "plain"
    indian, western = bool(INDIAN.match(t)), bool(WESTERN.match(t))
    if indian and western:
        return "either"
    if indian:
        return "indian"
    if western:
        return "western"
    return None


def group_indian(value: float) -> str:
    """1234567.5 -> '12,34,567.50' (no symbol)."""
    sign = "-" if value < 0 else ""
    whole, frac = f"{abs(value):.2f}".split(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        parts = []
        while len(head) > 2:
            parts.insert(0, head[-2:])
            head = head[:-2]
        if head:
            parts.insert(0, head)
        whole = ",".join(parts + [tail])
    return f"{sign}{whole}.{frac}"


def format_inr(value: float) -> str:
    """1234567.5 -> '₹12,34,567.50'."""
    return f"₹{group_indian(value)}"
