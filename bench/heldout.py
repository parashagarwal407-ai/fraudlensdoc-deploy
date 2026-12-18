"""Held-out editor test: statements edited by hand in editors the team never develops with.

    python -m bench.heldout prepare   # fictional originals + answer sheet + instructions
    (someone outside the team edits them, following INSTRUCTIONS.md)
    python -m bench.heldout score     # results per editor -> bench/heldout_test/results.md

Everything here is fictional. The editors are listed in bench/config.toml. The person
editing records nothing: the answer sheet already says which amount to change and to what.
"""

from __future__ import annotations

import argparse
import csv
import random
import re
import tomllib
from datetime import date
from pathlib import Path

from bench.banks import BANKS, render_statement
from bench.people import make_account, make_person
from doctrace.money import group_indian
from doctrace.parse.pdf import parse_pdf
from doctrace.parse.statement import parse_statement
from doctrace.pipeline import analyze
from doctrace.provenance.fingerprint import ProvenanceModel

DIR = Path("bench/heldout_test")
SEED = 11  # different from the benchmark's, so these statements are new to the model
PER_BANK = 3
DATA = "FraudLensDoc-Bench held-out editors (fictional banks, edited by hand outside the team)"


def editors() -> list[str]:
    cfg = tomllib.loads(Path("bench/config.toml").read_text(encoding="utf-8"))
    return cfg["held_out_editors"]["names"]


def slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def prepare() -> None:
    rng = random.Random(SEED)
    (DIR / "originals").mkdir(parents=True, exist_ok=True)
    sheet = []
    n = 0
    for key, bank in BANKS.items():
        for _ in range(PER_BANK):
            n += 1
            name = f"H{n:02d}-{key}.pdf"
            acct = make_account(rng, bank, make_person(rng, f"H{n:02d}"), date(2026, 7, 1))
            path = DIR / "originals" / name
            render_statement(bank, acct, path, created=acct.end)
            st = parse_statement(parse_pdf(path))
            # change a credit that isn't the first or last line of its page
            pick = rng.choice([t for t in st.txns if t.credit and 2 <= t.line]
                              or [t for t in st.txns if t.credit])
            new = round(pick.credit * rng.choice([2, 2.5, 3]) / 100) * 100
            style = "," in pick.amount_text
            sheet.append({
                "file": name, "page": pick.page + 1, "line": pick.line,
                "date": f"{pick.date:%d-%m-%Y}", "old": pick.amount_text,
                "new": group_indian(new) if style else f"{new:.2f}",
            })
    with open(DIR / "answer_sheet.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(sheet[0]))
        w.writeheader()
        w.writerows(sheet)
    (DIR / "INSTRUCTIONS.md").write_text(instructions(sheet), encoding="utf-8")
    print(f"Wrote {len(sheet)} fictional statements, the answer sheet and INSTRUCTIONS.md "
          f"to {DIR}/")


def instructions(sheet: list[dict]) -> str:
    lines = [
        "# Held-out editor test: instructions for the editor",
        "",
        "Thank you for helping. All statements here are fictional; no real person or bank.",
        "",
        "For each editor below, take **three** different files from `originals/` (any three)",
        "and in each one change **one amount**, exactly as listed in the table: find the line",
        "by page, line number and date, and replace the old amount with the new one. Make it",
        "look as real as you can. Don't fix any other number.",
        "",
        "Save each result as `edited/<editor folder>/<same file name>`.",
        "Then take **one more** original, open it in the same editor, change nothing, and",
        "save it as `resaved/<editor folder>/<same file name>`. This tests false alarms.",
        "",
        "| Editor | Folder name | Notes |",
        "|---|---|---|",
    ]
    for e in editors():
        note = ""
        if "Print to PDF" in e:
            note = ("Not an editor: edit a copy in any other tool first, then print it with "
                    "Microsoft Print to PDF. A forger does this to wipe editing traces.")
        elif "iLovePDF" in e:
            note = "Use the online 'Edit PDF' tool; fictional files only."
        lines.append(f"| {e} | `{slug(e)}` | {note} |")
    lines += ["", "## What to change", "",
              "| File | Page | Line | Date | Old amount | New amount |",
              "|---|---|---|---|---|---|"]
    for r in sheet:
        lines.append(f"| {r['file']} | {r['page']} | {r['line']} | {r['date']} | {r['old']} "
                     f"| {r['new']} |")
    lines += ["", "If an editor can't open a file or can't change the amount, skip it and "
              "write a line in `notes.txt` saying which and why.", ""]
    return "\n".join(lines)


def score() -> None:
    model = ProvenanceModel.load(Path("bench/out/model.json"))
    sheet = {r["file"]: r for r in csv.DictReader(open(DIR / "answer_sheet.csv", encoding="utf-8"))}
    out = [f"# Held-out editor results\n\nData: {DATA}. Provenance model trained on the "
           "benchmark's training split only.\n",
           "| Editor | Edited: flagged | Edited: hold or review | Edited: located | "
           "Re-saved unchanged: flagged |", "|---|---|---|---|---|"]
    totals = [0, 0, 0, 0, 0, 0]
    for e in editors():
        edited = sorted((DIR / "edited" / slug(e)).glob("*.pdf"))
        resaved = sorted((DIR / "resaved" / slug(e)).glob("*.pdf"))
        if not edited and not resaved:
            out.append(f"| {e} | not done | | | |")
            continue
        flagged = strong = located = 0
        for p in edited:
            rep = analyze(p, model)
            want = sheet.get(p.name, {})
            flagged += rep.action != "continue"
            strong += rep.action in ("manual_review", "hold")
            located += any(f.page == int(want.get("page", 0)) - 1 and want
                           and (want["new"] in f.message or want["old"] in f.message)
                           for f in rep.findings)
        false = sum(analyze(p, model).action != "continue" for p in resaved)
        out.append(f"| {e} | {flagged}/{len(edited)} | {strong}/{len(edited)} | "
                   f"{located}/{len(edited)} | {false}/{len(resaved)} |")
        for i, v in enumerate((flagged, strong, located, len(edited), false, len(resaved))):
            totals[i] += v
    f, s, loc, n, fa, nr = totals
    out.append(f"| **All** | **{f}/{n}** | **{s}/{n}** | **{loc}/{n}** | **{fa}/{nr}** |")
    out.append("\nA re-saved file that is flagged usually goes to Account Aggregator step-up: "
               "the editor's name is in the file even though nothing changed.")
    if not n and not nr:
        out = ["# Held-out editor results\n\nNo edited or re-saved files found under "
               f"{DIR}/edited or {DIR}/resaved yet, so there is nothing to score. See "
               "INSTRUCTIONS.md."]
    text = "\n".join(out) + "\n"
    (DIR / "results.md").write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("step", choices=["prepare", "score"])
    {"prepare": prepare, "score": score}[ap.parse_args().step]()
