"""A case note a credit officer can paste into the file. Every sentence cites its finding.

Built from templates, not a language model: nothing can be invented, and no document data
leaves the machine.
"""

from __future__ import annotations

from datetime import date

from doctrace.checks import income
from doctrace.export import MIN_SEVERITY, STATUS_LABELS, UNCHECKED, status
from doctrace.money import format_inr
from doctrace.pipeline import Report

NEXT = {
    "continue": ["Continue the normal process."],
    "aa_step_up": ["Ask the applicant to share the statement through the Account Aggregator "
                   "network, or for the bank's original PDF.",
                   "Tell the applicant this is a request for a better copy, not a refusal."],
    "manual_review": ["Open the highlighted lines and compare them with the cited evidence.",
                      "Ask for an Account Aggregator copy and compare it here.",
                      "Give the applicant a chance to explain before any decision."],
    "hold": ["Pause disbursal.",
             "Ask for an Account Aggregator copy and compare it here.",
             "Check linked applications from the same agent, employer or device.",
             "Give the applicant a chance to explain before any decision."],
}
# What the comparison with the bank's own record (Account Aggregator data) showed. Differences
# are listed as evidence instead.
BANK_RESULT = {
    "matches": "Every transaction matches the bank's own record received through the Account "
               "Aggregator. The name and account number were not compared.",
    "rows match": "Every amount matches the bank's own record received through the Account "
                  "Aggregator, but other evidence below isn't settled by it.",
    "partly covered": "No difference from the bank's own record was found, but that record covers "
                      "only part of the statement's dates.",
    "partly read": "No difference from the bank's own record was found, but some rows "
                   "couldn't be read.",
    "other account": "The Account Aggregator data received shares almost no rows with this "
                     "statement, so nothing was concluded from it.",
}


def case_note(rep: Report, bank_name: str = "", ring: str = "", today: date | None = None) -> str:
    st = status(rep)
    kind = {"statement": "bank statement", "payslip": "payslip"}.get(rep.kind, "document")
    out = [f"# Case note: {rep.name}", "", f"Date: {(today or date.today()):%d-%m-%Y}", ""]
    out.append(f"**Suggested action: {STATUS_LABELS[st]}** (document risk {rep.risk:.2f} of 1). "
               "A reviewer decides.")
    out.append("")
    of = f" naming {bank_name}" if bank_name else ""
    out.append(f"This is a {rep.parsed.page_count}-page {kind}{of}"
               f"{', read from a scan' if rep.parsed.ocr else ''}.")
    if rep.statement and rep.statement.readable:
        out.append(f"{len(rep.statement.txns)} transactions were read and rechecked.")
        inc = income.read(rep.statement)
        if inc.usual:
            out.append(f"It shows {len(inc.credits)} salary credit(s), usually "
                       f"{format_inr(inc.usual)}.")
    if rep.bank_check in BANK_RESULT:
        out.append(BANK_RESULT[rep.bank_check])
    reasons = [f for f, _ in (rep.score.reasons if rep.score else []) if f.severity >= MIN_SEVERITY]
    out += ["", "## Evidence", ""]
    if not reasons:
        out.append("Nothing could be checked, because the file couldn't be read."
                   if st in UNCHECKED else "No warning signs were found.")
    for i, f in enumerate(reasons, 1):
        out.append(f"{i}. {f.message} [F{i}: {f.check_id}"
                   f"{'' if f.page is None else f', page {f.page + 1}'}]")
    if ring:
        out += ["", "## Linked applications", "", ring]
    out += ["", "## Next steps", "", *(f"- {s}" for s in NEXT.get(rep.action, []))]
    return "\n".join(out) + "\n"
