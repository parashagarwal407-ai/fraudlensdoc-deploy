"""Indian banking formats: IFSC codes, UPI/IMPS/NEFT references, dates, digit grouping."""

from __future__ import annotations

import gzip
import json
import re
from collections import Counter
from datetime import timedelta
from functools import lru_cache
from pathlib import Path

from doctrace.checks.timestamps import SLACK_DAYS
from doctrace.finding import Finding
from doctrace.money import grouping_style, parse_amount
from doctrace.parse.statement import Statement

IFSC_FULL = re.compile(r"^[A-Z]{4}0[A-Z0-9]{6}$")
# (name, pattern capturing the reference, rule for a valid reference, plain description)
REFERENCES = [
    ("UPI", re.compile(r"\bUPI/(?:DR|CR)/(\w+)/"), re.compile(r"^\d{12}$"),
     "a 12-digit UPI reference"),
    ("IMPS", re.compile(r"\bIMPS/P2[AM]/(\w+)/"), re.compile(r"^\d{12}$"),
     "a 12-digit IMPS reference"),
    # NEFT UTRs come in a 16-character and a newer 22-character form
    ("NEFT", re.compile(r"\bNEFT/([A-Z]{4}N\w*)/"), re.compile(r"^[A-Z]{4}N(\d{11}|\d{17})$"),
     "a 16- or 22-character NEFT UTR"),
]


REGISTRY = Path(__file__).parents[1] / "data" / "ifsc.json.gz"


@lru_cache(maxsize=1)
def _registry() -> dict[str, set[str]]:
    """Every branch code per bank, from Razorpay's open IFSC list (MIT licence)."""
    raw = json.loads(gzip.decompress(REGISTRY.read_bytes()))
    return {bank: {str(b).zfill(6) for b in branches} for bank, branches in raw.items()}


def ifsc_exists(code: str) -> bool:
    return code[5:] in _registry().get(code[:4], set())


def ifsc_registry(st: Statement, known_prefixes: frozenset[str] = frozenset()) -> list[Finding]:
    """The account's own IFSC should be a real branch. `known_prefixes` are banks already
    modelled on this machine (the fictional test banks), which aren't in the public list."""
    for code in st.ifsc_labelled:
        if IFSC_FULL.match(code) and code[:4] not in known_prefixes and not ifsc_exists(code):
            return [Finding("integrity.ifsc_unknown", "integrity", 0.5,
                            f"The IFSC code '{code}' isn't in the public list of bank branches. "
                            "It may be invented, or a branch opened after the list was made.",
                            evidence={"ifsc": code})]
    return []


def ifsc(st: Statement) -> list[Finding]:
    # a code has letters and digits; a label followed by a plain word, or by the MICR code or
    # customer number from the next column, is just layout
    codes = [c for c in st.ifsc_labelled
             if any(ch.isdigit() for ch in c) and any(ch.isalpha() for ch in c)]
    bad = [c for c in codes if not IFSC_FULL.match(c)]
    if not bad:
        return []
    return [Finding("integrity.ifsc_format", "integrity", 0.6,
                    f"The IFSC code '{bad[0]}' isn't in the official format (4 letters, a zero, "
                    "then 6 letters or digits).", evidence={"ifsc": bad[0]})]


def references(st: Statement, ocr: bool = False) -> list[Finding]:
    bad = []
    total = 0
    for t in st.txns:
        for name, pattern, rule, desc in REFERENCES:
            m = pattern.search(t.narration)
            if m and 2 * sum(ch.isdigit() for ch in m.group(1)) < len(m.group(1)):
                continue  # a payee's name, such as NEFT/KIRAN/, not a reference
            total += bool(m)
            if m and not rule.match(m.group(1)):
                bad.append((t, name, m.group(1), desc))
    if not bad or (ocr and len(bad) < 0.2 * total):  # a few misread digits prove nothing
        return []
    t, name, ref, desc = bad[0]
    # references on a scan aren't read a second time as the sums are, so they only add a question
    sev = 0.6 if len(bad) >= 2 and not ocr else 0.3
    return [Finding("integrity.reference_format", "integrity", sev,
                    f"{len(bad)} transaction reference(s) don't follow Indian payment formats. "
                    f"For example, page {t.page + 1} line {t.line}: the {name} reference '{ref}' "
                    f"should be {desc}.", t.page, t.row_bbox,
                    {"count": len(bad), "example": ref, "kind": name})]


def date_order(st: Statement) -> list[Finding]:
    out = []
    dated = [t for t in st.txns if t.date]
    for a, b in zip(dated, dated[1:], strict=False):
        if b.date < a.date and not b.gap_before:  # another account's table starts again
            out.append(Finding("integrity.date_order", "integrity", 0.5,
                               f"Page {b.page + 1}, line {b.line}: the date {b.date:%d-%m-%Y} "
                               f"comes before the previous line's date {a.date:%d-%m-%Y}.",
                               b.page, b.row_bbox))
            break
    if st.period:
        start, end = st.period
        late = timedelta(days=SLACK_DAYS)  # a card payment can be posted days after its date
        outside = [t for t in dated if not start - late <= t.date <= end + late]
        if outside:
            t = outside[0]
            out.append(Finding("integrity.date_period", "integrity", 0.5,
                               f"{len(outside)} transaction(s) fall outside the statement period "
                               f"{start:%d-%m-%Y} to {end:%d-%m-%Y}, e.g. page {t.page + 1} line "
                               f"{t.line}.", t.page, t.row_bbox))
    return out


def grouping(st: Statement) -> list[Finding]:
    """A statement uses one style of digit grouping; one odd amount stands out."""
    words = [w for t in st.txns for w in t.amount_words]
    styles = [(w, grouping_style(w.text)) for w in words]
    big = [(w, s) for w, s in styles if s in ("indian", "western", "plain")
           and parse_amount(w.text) >= 100000]
    if len(big) < 5:
        return []
    common, _ = Counter(s for _, s in big).most_common(1)[0]
    odd = [w for w, s in big if s != common]
    if not odd or len(odd) > 2:
        return []
    w = odd[0]
    return [Finding("integrity.digit_grouping", "integrity", 0.6,
                    f"On page {w.page + 1}, '{w.text}' uses a different digit grouping from the "
                    f"rest of the statement ({common}).", w.page, w.bbox,
                    {"value": w.text, "usual": common})]


def run(st: Statement, known_prefixes: frozenset[str] = frozenset(), ocr: bool = False
        ) -> list[Finding]:
    if not st.txns and not st.ifsc_labelled:
        return []
    if ocr:  # dates, codes and separators can be misread, so only a clear pattern counts
        return references(st, ocr=True)
    return (ifsc(st) + ifsc_registry(st, known_prefixes) + references(st) + date_order(st)
            + grouping(st))
