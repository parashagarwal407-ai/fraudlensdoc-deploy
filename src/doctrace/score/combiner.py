"""Combine findings into one document risk score.

A transparent rule score instead of a trained model: each finding adds evidence,
weighted by how specific its check is, using a noisy-OR so that several weak
signals add up but never pass 1.0. Every point of risk traces back to a finding,
so the reasons shown to the reviewer are exact, not estimated.
"""

from __future__ import annotations

from dataclasses import dataclass

from doctrace.finding import Finding

# How much one finding from each check can move the score (before its own severity).
WEIGHTS = {
    "bank.amount_differs": 1.0,
    "bank.row_unknown": 1.0,
    "bank.row_missing": 1.0,
    "bank.balance_differs": 1.0,
    "bank.narration_differs": 0.6,
    "integrity.revision_change": 1.0,
    "integrity.hidden_text": 1.0,
    "integrity.running_balance": 0.95,
    "integrity.payslip_net": 0.95,
    "integrity.payslip_gross": 0.9,
    "integrity.payslip_total_deductions": 0.85,
    "integrity.font_mismatch": 0.8,
    "integrity.late_text": 0.8,
    "integrity.rewritten_rows": 0.8,
    "integrity.payslip_pf": 0.7,
    "integrity.payslip_pt": 0.7,
    "integrity.closing_balance": 0.7,
    "integrity.reference_format": 0.7,
    "integrity.ifsc_format": 0.7,
    "integrity.digit_grouping": 0.7,
    "integrity.reference_date": 0.8,
    "integrity.reference_pattern": 0.7,
    "integrity.ifsc_unknown": 0.6,
    "integrity.income_jump": 0.5,
    "integrity.scan_patch": 0.8,
    "integrity.scan_origin": 1.0,
    "integrity.scan_unread": 1.0,
    "integrity.scan_payslip": 1.0,
    "integrity.not_read": 1.0,
    "integrity.date_order": 0.6,
    "integrity.date_period": 0.6,
    "integrity.font_copies": 0.5,
    "integrity.editor_metadata": 0.6,
    "integrity.revision_unreadable": 0.5,
    "integrity.dates": 0.4,
    "integrity.resave": 0.3,
    "provenance.producer": 0.7,
    "provenance.fonts": 0.7,
    "provenance.page_layout": 0.7,
    "provenance.creator": 0.5,
    "provenance.encryption": 0.5,
    "provenance.page_size": 0.5,
    "provenance.pdf_version": 0.4,
    "provenance.xref_stream": 0.4,
    "provenance.has_xmp": 0.3,
}
DEFAULT_WEIGHT = 0.5
# Evidence about the file's wrapper only. Honest people cause these too: removing a password,
# or forwarding a file through another program. On its own it's a reason to ask for a cleaner
# copy, never to accuse, so the risk stays below the manual-review line.
WRAPPER = {"integrity.editor_metadata", "integrity.dates", "integrity.resave",
           "integrity.revision_unreadable", "provenance.producer", "provenance.creator",
           "provenance.encryption", "provenance.pdf_version", "provenance.xref_stream",
           "provenance.has_xmp"}
WRAPPER_CAP = 0.5
# Questions about where a file came from or what we could read, not signs that it was changed.
DOUBTS = WRAPPER | {"integrity.scan_origin", "integrity.scan_unread", "integrity.scan_payslip",
                    "integrity.not_read"}
FIRM = 0.3  # a finding about the content below this is a doubt, not a claim that it was changed


@dataclass
class Score:
    risk: float
    reasons: list[tuple[Finding, float]]  # finding and its share of the risk, largest first
    wrapper_only: bool = False  # only the file's wrapper differs; nothing in its content does
    content: bool = False  # something firm was found in the content, not only in the wrapper
    looks_edited: bool = False  # firm evidence of a change, not only a doubt


def combine(findings: list[Finding]) -> Score:
    # one contribution per check: repeated findings from the same check don't stack
    best: dict[str, Finding] = {}
    for f in findings:
        if f.check_id not in best or f.severity > best[f.check_id].severity:
            best[f.check_id] = f
    keep = 1.0
    parts = []
    for f in best.values():
        p = min(1.0, WEIGHTS.get(f.check_id, DEFAULT_WEIGHT) * f.severity)
        keep *= 1 - p
        parts.append((f, p))
    risk = 1 - keep
    told = {f.check_id for f in best.values() if f.severity >= 0.2}
    wrapper_only = bool(told) and told <= WRAPPER
    content = any(f.severity >= FIRM and f.check_id not in WRAPPER for f in best.values())
    if told and not content:
        risk = min(risk, WRAPPER_CAP)
    total = sum(p for _, p in parts) or 1.0
    reasons = sorted(((f, risk * p / total) for f, p in parts), key=lambda x: -x[1])
    edited = any(f.severity >= FIRM and f.check_id not in DOUBTS for f in best.values())
    return Score(round(risk, 3), reasons, wrapper_only, content, edited)
