"""A ready-made batch of fictional applications for the Rings page, with an answer key.

    python -m bench.batch     # -> bench/out/batch/

Fourteen applications: one ring of five, a family sharing one phone, an honest agent who ran
three customers' files through the same program, one unrelated forger and two ordinary people.
Uses its own random seed, so the benchmark's numbers don't depend on it.
"""

from __future__ import annotations

import csv
import io
import random
import shutil
import zipfile
from dataclasses import replace
from pathlib import Path

import pymupdf

from bench.banks import BANKS
from bench.generate import CREDIT_X, OUT, RING_KITS, genuine
from bench.people import EMPLOYERS, make_person
from bench.tamper import KITS, edit_statement

DIR = OUT / "batch"
SEED = 2026
RING_EMPLOYERS = [("Tulip Arcade Supplies", True, 200), ("Moonlit Packaging Works", True, 200)]
STORIES = {
    "ring": "Ring: the same forgery kit, agent, phones and little-known employers",
    "ring-clean": "Ring member whose own document is clean",
    "family": "Family sharing one phone: not a ring",
    "same-program": "Honest customer; the agent ran the file through a common program",
    "lone-forger": "Forged, but not connected to anyone",
    "ordinary": "Ordinary honest customer",
}


def build(out: Path = DIR, seed: int = SEED) -> Path:
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    rng = random.Random(seed)
    banks = list(BANKS)

    def device() -> str:
        return f"DEV-{rng.getrandbits(32):08x}"

    ring_phones, home_phone = [device(), device()], device()
    plan = [("ring", "DSA-41", RING_EMPLOYERS[i % 2], ring_phones[i % 2]) for i in range(4)]
    plan += [("ring-clean", "DSA-41", RING_EMPLOYERS[0], ring_phones[1])]
    plan += [("family", "DSA-07", EMPLOYERS[i], home_phone) for i in range(3)]
    plan += [("same-program", "DSA-03", EMPLOYERS[3 + i], device()) for i in range(3)]
    plan += [("lone-forger", "DSA-12", EMPLOYERS[6], device())]
    plan += [("ordinary", "DSA-07", EMPLOYERS[7], device()),
             ("ordinary", "DSA-01", EMPLOYERS[1], device())]
    rng.shuffle(plan)

    rows = []
    for n, (story, agent, employer, phone) in enumerate(plan, 1):
        path = out / f"application-{n:02d}.pdf"
        person = replace(make_person(rng, f"B{n:02d}"), employer=employer)
        kit = {"ring": RING_KITS[0], "lone-forger": KITS["clearedit"]}.get(story)
        made = path.with_suffix(".src.pdf") if kit or story == "same-program" else path
        genuine(rng.choice(banks), person, made, rng)
        if kit:
            edit_statement(made, path, kit, rng, prefer_credit_x=CREDIT_X)
        elif made != path:
            with pymupdf.open(made) as doc:
                meta = {k: v for k, v in doc.metadata.items() if k not in ("format", "encryption")}
                doc.set_metadata({**meta, "producer": "HandyPDF Compress 3.1"})
                doc.save(path, garbage=3, deflate=True, encryption=pymupdf.PDF_ENCRYPT_NONE)
        if made != path:
            made.unlink()
        rows.append({"file": path.name, "application": f"APP-{n:02d}", "agent": agent,
                     "employer": employer[0], "device": phone, "story": story})
    for name, columns in (("applications.csv", list(rows[0])[:-1]),
                          ("answers.csv", ["file", "application", "story"])):
        with open(out / name, "w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=columns, extrasaction="ignore")
            w.writeheader()
            w.writerows(rows)
    return out


def files(folder: Path = DIR) -> list[Path]:
    """What a reviewer uploads: the documents and the details, without the answer key."""
    return [*sorted(folder.glob("application-*.pdf")), folder / "applications.csv"]


def as_zip(folder: Path = DIR) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for f in files(folder):
            z.write(f, f"fraudlens-batch/{f.name}")
    return buf.getvalue()


if __name__ == "__main__":
    print(f"{len(files(build())) - 1} fictional applications written to {DIR}/")
