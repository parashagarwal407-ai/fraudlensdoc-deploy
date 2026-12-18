"""Run the full pipeline on the team's private documents in data/private/.

    python -m bench.evaluate_private               # print the results
    python -m bench.evaluate_private --save-model  # also save data/private/model.json


Prints counts and check names only: never document text, amounts, names or file
names. Genuine files are scored leave-one-out: each one is compared with a model
trained on the *other* genuine files of its bank. Nothing derived from real banks
is written outside data/private/. The saved model lets the reviewer app recognise the
real banks on this machine only.
"""

from __future__ import annotations

import argparse
import hashlib
from collections import Counter
from pathlib import Path

from doctrace.parse.pdf import parse_pdf
from doctrace.pipeline import analyze
from doctrace.provenance.fingerprint import ProvenanceModel

DATA = Path("data/private")


def short_id(path: Path) -> str:
    return hashlib.sha1(path.read_bytes()).hexdigest()[:8]


def passwords() -> list[str]:
    f = DATA / "passwords.txt"
    if not f.exists():
        return []
    lines = f.read_text(encoding="utf-8").splitlines()
    return [x.strip() for x in lines if x.strip() and not x.startswith("#")]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--save-model", action="store_true",
                    help="save real-bank fingerprints to data/private/model.json")
    args = ap.parse_args()
    pw = passwords()
    sets = {s: sorted((DATA / s).glob("*/*.pdf")) for s in ("genuine", "edited", "rebuilt")}
    genuine = {p: parse_pdf(p, pw) for p in sets["genuine"]}
    by_bank: dict[str, list[Path]] = {}
    for p in sets["genuine"]:
        by_bank.setdefault(p.parent.name, []).append(p)

    def model_without(exclude: Path | None) -> ProvenanceModel:
        return ProvenanceModel.train({b: [genuine[p] for p in ps if p != exclude]
                                      for b, ps in by_bank.items()},
                                     display={b: b.upper() for b in by_bank})

    full = model_without(None)
    if args.save_model:
        full.save(DATA / "model.json")
        print(f"Saved fingerprints for {len(full.banks)} banks to data/private/model.json "
              "(git-ignored; never publish it).")
    rows = []
    for set_name, paths in sets.items():
        for p in paths:
            model = model_without(p) if set_name == "genuine" else full
            # the folder names the bank the statement claims to be from
            # (skipped when that bank has too few other genuine files to model)
            rep = analyze(p, model, passwords=pw, bank=p.parent.name,
                          use_provenance=p.parent.name in model.banks)
            rows.append((set_name, p.parent.name, short_id(p), rep))

    print("FraudLensDoc: full pipeline on the private set (real documents)")
    print("=" * 66)
    for set_name in ("genuine", "edited", "rebuilt"):
        rs = [r for r in rows if r[0] == set_name]
        if not rs:
            continue
        flagged = [r for r in rs if r[3].action != "continue"]
        print(f"\n{set_name}: {len(flagged)}/{len(rs)} flagged")
        for _s, bank, sid, rep in rs:
            checks = sorted({f.check_id for f in rep.findings if f.severity >= 0.2})
            rows_read = len(rep.statement.txns) if rep.statement else 0
            print(f"  [{sid}] {bank:5} risk {rep.risk:.2f} {rep.action:13} rows read {rows_read:4}"
                  f"  {', '.join(checks) or '-'}")
        reasons = Counter(f.check_id for *_, rep in rs for f in rep.findings
                          if f.severity >= 0.2)
        print("  checks that fired:", dict(reasons.most_common()))


if __name__ == "__main__":
    main()
