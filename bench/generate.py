"""Build FraudLensDoc-Bench: fictional banks, tampered copies and a simulated application stream.

    python -m bench.generate --seed 7

Everything is fictional and reproducible from the seed: two runs give the same manifest,
stream, model and the same text and metadata in every PDF. The PDF bytes differ between runs
(random file IDs and encryption salts). Output goes to bench/out/.
"""

from __future__ import annotations

import argparse
import csv
import random
import shutil
import time
from dataclasses import replace
from datetime import date
from pathlib import Path

import pymupdf

from bench.banks import BANKS, Account, render_statement
from bench.people import Person, make_account, make_person, render_payslip
from bench.tamper import KITS, Kit, edit_payslip, edit_statement
from doctrace.parse.pdf import parse_pdf
from doctrace.provenance.fingerprint import ProvenanceModel

OUT = Path("bench/out")
CREDIT_X = 480  # right edge of the credit column in the fictional layouts
STARTS = [date(2026, 6, 1), date(2026, 7, 1), date(2026, 8, 1)]

# Each simulated ring reuses one kit with fixed habits, so its documents share DNA.
RING_KITS = [
    Kit("ring-a", "FastFix Editor 3.0", "overlay", font="heit", size_delta=0.3),
    Kit("ring-b", "MendPDF 1.1", "redact", font="cour", size_delta=-0.2),
    Kit("ring-c", "ProStatement Builder 2.2", "rebuild", font="heit"),
    Kit("ring-d", "", "careful"),  # leaves almost no DNA: found through devices and employers
]
# little-known employers named by ring members (two per ring) and by a few genuine applicants
RING_EMPLOYERS = ["Shree Ganesh Traders", "Om Sai Enterprises", "Lotus Consultancy",
                  "Blue Fern Services", "Metro Star Agencies", "Ganga Fab Works",
                  "Navkar Supplies", "Pixel Kraft Studio"]
GENUINE_SMALL = ["Coastal Agro Exports", "Sunrise Dental Clinic", "Prism Data Labs",
                 "Hilltop Bakers", "Riverbend Tutors", "Saffron Events"]


def lone_kit(rng: random.Random) -> Kit:
    """A lone forger: a common tool, with their own font and size habits."""
    base = KITS[rng.choice(["quickedit", "clearedit", "silentfix"])]
    if base.kind == "careful":
        return base
    return replace(base, font=rng.choice(["helv", "tiro", "cour", "heit", None]),
                   size_delta=rng.choice([0.0, 0.3, 0.5, -0.2]))


def rebuild(bank_key: str, person: Person, path: Path, kit: Kit, rng: random.Random) -> None:
    bank = BANKS[bank_key]
    acct = make_account(rng, bank, person, rng.choice(STARTS), sloppy_refs=kit.name in
                        ("stmtmaker", "ring-c"), dated_refs=False)
    render_statement(bank, acct, path, created=acct.end, producer=kit.producer, creator="",
                     font=kit.font, page_size=(612, 792) if kit.name == "stmtmaker" else None,
                     encryption=pymupdf.PDF_ENCRYPT_NONE)


def genuine(bank_key: str, person: Person, path: Path, rng: random.Random) -> Account:
    bank = BANKS[bank_key]
    acct = make_account(rng, bank, person, rng.choice(STARTS))
    render_statement(bank, acct, path, created=acct.end)
    return acct


def main(seed: int = 7, per_bank: int = 40, stream_genuine: int = 300) -> None:
    t0 = time.time()
    rng = random.Random(seed)
    if OUT.exists():
        shutil.rmtree(OUT)
    manifest: list[dict] = []

    def add(**row) -> None:
        manifest.append({"file": "", "set": "", "bank": "", "split": "", "kit": "", "kind": "",
                         "person": "", "employer": "", "page": "", "old": "", "new": "",
                         "pair": "", "ring": "", **row})

    pid = 0

    def person() -> Person:
        nonlocal pid
        pid += 1
        return make_person(rng, f"P{pid:04d}")

    # 1. genuine statements (half train, half test) and one payslip per person
    test_people: list[tuple[str, Person, Path, Path]] = []
    for key in BANKS:
        for i in range(per_bank):
            p = person()
            split = "train" if i < per_bank // 2 else "test"
            path = OUT / "genuine" / key / f"{p.pid}.pdf"
            path.parent.mkdir(parents=True, exist_ok=True)
            acct = genuine(key, p, path, rng)
            add(file=str(path.relative_to(OUT)), set="genuine", bank=key, split=split,
                person=p.pid, employer=p.employer[0])
            slip = OUT / "payslips" / "genuine" / f"{p.pid}.pdf"
            slip.parent.mkdir(parents=True, exist_ok=True)
            render_payslip(p, acct.start, slip)
            add(file=str(slip.relative_to(OUT)), set="payslip", split=split, person=p.pid,
                employer=p.employer[0], pair=str(path.relative_to(OUT)))
            if split == "test":
                test_people.append((key, p, path, slip))

    # 2. edited copies of test statements, one per lone forger
    for i, (key, p, src, _) in enumerate(test_people):
        kit = lone_kit(rng)
        dst = OUT / "edited" / key / f"E{i + 1:03d}-{p.pid}.pdf"
        dst.parent.mkdir(parents=True, exist_ok=True)
        e = edit_statement(src, dst, kit, rng, prefer_credit_x=CREDIT_X)
        if e:
            add(file=str(dst.relative_to(OUT)), set="edited", bank=key, split="test",
                kit=kit.name, kind=kit.kind, person=p.pid, page=e.page, old=e.old, new=e.new,
                pair=str(src.relative_to(OUT)))

    # 3. statements rebuilt from scratch by forgery kits, claiming each bank
    for key in BANKS:
        for i in range(10):
            kit = KITS["stmtmaker"] if i % 2 == 0 else KITS["docforge"]
            p = person()
            dst = OUT / "rebuilt" / key / f"R{i + 1:02d}-{p.pid}.pdf"
            dst.parent.mkdir(parents=True, exist_ok=True)
            rebuild(key, p, dst, kit, rng)
            add(file=str(dst.relative_to(OUT)), set="rebuilt", bank=key, split="test",
                kit=kit.name, kind="rebuild", person=p.pid)

    # 4. edited payslips
    for i, (_, p, src_stmt, slip) in enumerate(test_people[:30]):
        mode = "net_only" if i % 2 == 0 else "consistent"
        dst = OUT / "payslips" / "edited" / f"PE{i + 1:02d}-{p.pid}.pdf"
        dst.parent.mkdir(parents=True, exist_ok=True)
        edit_payslip(slip, dst, mode, rng, p.salary())
        add(file=str(dst.relative_to(OUT)), set="payslip_edited", split="test", kind=mode,
            person=p.pid, employer=p.employer[0], pair=str(src_stmt.relative_to(OUT)))

    # 5. provenance model from the training split only
    train: dict[str, list] = {}
    for row in manifest:
        if row["set"] == "genuine" and row["split"] == "train":
            train.setdefault(row["bank"], []).append(parse_pdf(OUT / row["file"]))
    model = ProvenanceModel.train(train, {k: b.name for k, b in BANKS.items()})
    model.save(OUT / "model.json")

    # 6. simulated application stream
    apps = simulate_stream(rng, manifest, person, stream_genuine)
    with open(OUT / "manifest.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(manifest[0]))
        w.writeheader()
        w.writerows(manifest)
    with open(OUT / "stream.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(apps[0]))
        w.writeheader()
        w.writerows(apps)
    counts: dict[str, int] = {}
    for row in manifest:
        counts[row["set"]] = counts.get(row["set"], 0) + 1
    print(f"FraudLensDoc-Bench (fictional banks) written to {OUT}/ in {time.time() - t0:.0f}s")
    for k, v in counts.items():
        print(f"  {k:16} {v}")
    print(f"  applications     {len(apps)} (simulated stream, {sum(bool(a['ring']) for a in apps)}"
          " in 4 rings)")


def simulate_stream(rng: random.Random, manifest: list[dict], person, n_genuine: int
                    ) -> list[dict]:
    """Applications with agent (DSA), employer and device. Labels are simulated."""
    apps: list[dict] = []
    dsas = [f"DSA-{i:02d}" for i in range(1, 31)]
    weights = [1 / (i + 1) for i in range(len(dsas))]  # a few agents bring most applications
    banks = list(BANKS)

    def new_app(doc: str, dsa: str, employer: str, device: str, truth: str, ring: str = ""):
        apps.append({"app_id": f"A{len(apps) + 1:04d}", "doc": doc, "dsa": dsa,
                     "employer": employer, "device": device, "truth": truth, "ring": ring})

    stream_dir = OUT / "stream"
    for i in range(n_genuine):
        p = person()
        key = rng.choice(banks)
        path = stream_dir / "genuine" / f"G{i + 1:03d}-{p.pid}.pdf"
        path.parent.mkdir(parents=True, exist_ok=True)
        genuine(key, p, path, rng)
        employer = p.employer[0] if rng.random() < 0.85 else rng.choice(GENUINE_SMALL)
        new_app(str(path.relative_to(OUT)), rng.choices(dsas, weights)[0], employer,
                f"DEV-{rng.getrandbits(32):08x}", "genuine")
    # a family sharing one phone: genuine, linked, and should NOT be flagged
    for j in range(3):
        apps[j]["device"] = apps[0]["device"]
        apps[j]["dsa"] = apps[0]["dsa"]
        apps[j]["truth"] = "genuine-family"
    # lone forgers: 30 edited or rebuilt documents, unrelated to each other
    forged = [r for r in manifest if r["set"] in ("edited", "rebuilt")]
    for row in rng.sample(forged, 30):
        new_app(row["file"], rng.choices(dsas, weights)[0], rng.choice(
            [e for e in [r["employer"] for r in manifest if r["employer"]]]),
            f"DEV-{rng.getrandbits(32):08x}", "lone-forgery")
    # four rings: one kit, one main agent, two fake employers, three phones, two clean members
    for r, kit in enumerate(RING_KITS):
        ring = f"ring-{'abcd'[r]}"
        agent = rng.choice(dsas[10:])
        devices = [f"DEV-{rng.getrandbits(32):08x}" for _ in range(3)]
        employers = RING_EMPLOYERS[2 * r : 2 * r + 2]
        for m in range(7):
            p = person()
            key = rng.choice(banks)
            path = stream_dir / ring / f"{ring}-{m + 1}-{p.pid}.pdf"
            path.parent.mkdir(parents=True, exist_ok=True)
            clean = m >= 5
            if clean:
                genuine(key, p, path, rng)
            elif kit.kind == "rebuild":
                rebuild(key, p, path, kit, rng)
            else:
                src = path.with_suffix(".src.pdf")
                genuine(key, p, src, rng)
                edit_statement(src, path, kit, rng, prefer_credit_x=CREDIT_X)
                src.unlink()
            new_app(str(path.relative_to(OUT)), agent if m != 4 else rng.choice(dsas),
                    employers[m % 2], devices[m % 3], "ring-clean" if clean else "ring-forgery",
                    ring)
    order = list(range(len(apps)))
    rng.shuffle(order)
    shuffled = [apps[i] for i in order]
    for n, a in enumerate(shuffled):
        a["app_id"] = f"A{n + 1:04d}"
    return shuffled


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--per-bank", type=int, default=40)
    ap.add_argument("--stream", type=int, default=300)
    args = ap.parse_args()
    main(args.seed, args.per_bank, args.stream)
