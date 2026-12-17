"""One call from PDF bytes to findings, risk, suggested action and forgery DNA."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from pathlib import Path

from doctrace.checks import balance, coverage, formats, income, payslip, scan, structure, timestamps
from doctrace.finding import Finding
from doctrace.parse import ocr
from doctrace.parse.payslip import Payslip, is_payslip, parse_payslip
from doctrace.parse.pdf import TOO_LARGE, ParsedDoc, parse_pdf
from doctrace.parse.statement import Statement, parse_statement
from doctrace.provenance.fingerprint import ProvenanceModel
from doctrace.rings.dna import dna_tokens
from doctrace.router import Action, route
from doctrace.score.combiner import Score, combine

log = logging.getLogger(__name__)


@dataclass
class Report:
    name: str
    kind: str  # statement | payslip | unreadable
    parsed: ParsedDoc
    statement: Statement | None = None
    payslip: Payslip | None = None
    bank: str | None = None
    findings: list[Finding] = field(default_factory=list)
    score: Score | None = None
    action: Action = "continue"
    dna: set[str] = field(default_factory=set)
    seconds: float = 0.0
    # after an AA comparison: "matches", "rows match", "differs", "partly covered",
    # "partly read" or "other account"
    bank_check: str = ""
    rows_reread: int = 0  # scanned rows whose numbers were read again before judging them

    @property
    def risk(self) -> float:
        return self.score.risk if self.score else 0.0


def analyze(source: str | Path | bytes, model: ProvenanceModel | None = None,
            passwords: tuple[str, ...] | list[str] = (), statement: Statement | None = None,
            name: str = "", use_provenance: bool = True, bank: str | None = None,
            use_ocr: bool = True) -> Report:
    """Run every check that applies.

    `statement` lets a payslip be matched to a statement. `bank` is the bank the applicant
    says the statement is from; without it the bank is read from the document.
    """
    t0 = time.perf_counter()
    pd = parse_pdf(source, passwords, name=name)
    rep = Report(pd.name, "unreadable", pd)
    if not pd.ok:
        msg = ("The file is locked; enter its password to check it." if pd.needs_password
               else "The file is too large to read safely. Ask for a smaller copy, or for the "
                    "bank's original PDF." if pd.error == TOO_LARGE
               else "The file can't be opened as a PDF. Damaged files need a manual review.")
        rep.findings = [Finding("integrity.unreadable", "integrity", 0.5 if not
                                pd.needs_password else 0.0, msg)]
    elif not pd.has_text and not (use_ocr and ocr.read_scan(pd)):
        rep.findings = [Finding("integrity.no_text", "integrity", 0.0,
                                "No text could be read (a poor scan?). Text checks were skipped.")]
        log.info("%s: no text layer", pd.name)
    else:
        if is_payslip(pd):
            rep.kind = "payslip"
            rep.payslip = parse_payslip(pd)
            found = payslip.run(rep.payslip, statement)
            rep.findings += (scan.payslip(found) if pd.ocr
                             else found + coverage.payslip(rep.payslip))
            rep.findings += structure.run(pd, None)
        else:
            rep.kind = "statement"
            rep.statement = parse_statement(pd)
            if pd.ocr:
                rep.rows_reread = ocr.repair(pd, rep.statement)
                rep.findings += scan.unverifiable(pd, rep.statement)
                rep.findings += scan.patches(pd, rep.statement)
            else:
                rep.findings += coverage.statement(pd, rep.statement)
            known = frozenset(p for b in (model.banks.values() if model else ())
                              for p in b["ifsc_prefixes"])
            rep.findings += structure.run(pd, rep.statement)
            rep.findings += balance.run(rep.statement)
            rep.findings += formats.run(rep.statement, known, ocr=pd.ocr)
            rep.findings += timestamps.run(rep.statement, ocr=pd.ocr)
            rep.findings += income.run(rep.statement)
            if model is not None and use_provenance and not pd.ocr:
                rep.bank = bank if bank in model.banks else model.claimed_bank(pd)
                rep.findings += model.check(pd, rep.bank)
    rep.score = combine(rep.findings)
    rep.action = route(rep.risk)
    if rep.kind == "unreadable" and rep.action == "continue":
        rep.action = "aa_step_up"  # nothing was checked, so there's nothing to clear it with
    # A file that only passed through another program holds no trace of a forger. Without this,
    # an honest agent who compresses every customer's PDF would look like a ring.
    rep.dna = dna_tokens(pd, rep.findings) if rep.score.content else set()
    rep.seconds = round(time.perf_counter() - t0, 3)
    return rep
