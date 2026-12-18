"""Train and honestly test the learned second opinion.

    python -m bench.learn           # needs bench.generate first; about 3 minutes

Training data is a separate fictional set (seed 101): genuine files, genuine files re-saved by
harmless tools, and forgeries from nine kits. Testing is leave-one-kit-out: each kit is
judged by a model that never saw it. False alarms are measured on FraudLensDoc-Bench's own
test split, which is never trained on. Writes src/doctrace/data/second_opinion.cbm.
"""

from __future__ import annotations

import csv
import random
import shutil
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import pymupdf

from bench.banks import BANKS, render_statement
from bench.generate import CREDIT_X, OUT, RING_KITS, STARTS, genuine, rebuild
from bench.people import make_account, make_person
from bench.tamper import KITS, edit_statement
from doctrace.pipeline import analyze
from doctrace.provenance.fingerprint import ProvenanceModel
from doctrace.score import learned

DIR = OUT / "learn"
SEED = 101
PER_KIT = 24
HARMLESS = ["Mail Gateway 4", "ScanMerge Desktop", "Branch Print Service", ""]


def harmless(src: Path, dst: Path, rng: random.Random) -> None:
    """What honest people do: remove the password, or pass the file through another program."""
    doc = pymupdf.open(src)
    tool = rng.choice(HARMLESS)
    if tool:
        meta = {k: v for k, v in doc.metadata.items() if k not in ("format", "encryption")}
        doc.set_metadata({**meta, "producer": tool, "modDate": "D:20261105101500+05'30'"})
    dst.parent.mkdir(parents=True, exist_ok=True)
    doc.save(dst, garbage=rng.choice([0, 3]), deflate=True)
    doc.close()


def build() -> list[tuple[str, str, int]]:
    """[(file, group, is_forged)]"""
    if DIR.exists():
        shutil.rmtree(DIR)
    rng = random.Random(SEED)
    out = []
    kits = [*KITS.values(), *RING_KITS]
    keys = list(BANKS)

    def fresh(name: str, i: int) -> tuple[str, Path]:
        key = keys[i % 3]
        path = DIR / name / key / f"{i:03d}.pdf"
        path.parent.mkdir(parents=True, exist_ok=True)
        return key, path

    for i in range(90):
        key, path = fresh("genuine", i)
        genuine(key, make_person(rng, f"L{i}"), path, rng)
        out.append((str(path), "genuine", 0))
        saved = DIR / "resaved" / key / f"{i:03d}.pdf"
        harmless(path, saved, rng)
        out.append((str(saved), "resaved", 0))
    for kit in kits:
        for i in range(PER_KIT):
            key, path = fresh(kit.name, i)
            p = make_person(rng, f"K{i}")
            if kit.kind == "rebuild":
                rebuild(key, p, path, kit, rng)
            else:
                src = path.with_suffix(".src.pdf")
                genuine(key, p, src, rng)
                edit_statement(src, path, kit, rng, prefer_credit_x=CREDIT_X)
                src.unlink()
            out.append((str(path), kit.name, 1))
    for i in range(PER_KIT):  # the bank's own software, with invented references
        key, path = fresh("clone", i)
        acct = make_account(rng, BANKS[key], make_person(rng, f"N{i}"), rng.choice(STARTS),
                            dated_refs=False)
        render_statement(BANKS[key], acct, path, created=acct.end)
        out.append((str(path), "clone", 1))
    # harmless re-saves of the benchmark's own test files, only for counting false alarms
    man = csv.DictReader(open(OUT / "manifest.csv", encoding="utf-8"))
    for i, r in enumerate(r for r in man if r["set"] == "genuine" and r["split"] == "test"):
        path = DIR / "test-resaved" / r["bank"] / f"{i:03d}.pdf"
        out.append((str(OUT / r["file"]), "test-genuine", 0))
        harmless(OUT / r["file"], path, rng)
        out.append((str(path), "test-resaved", 0))
    return out


_model = None


def _init() -> None:
    global _model
    _model = ProvenanceModel.load(OUT / "model.json")


def _features(path: str) -> tuple[list[float], float]:
    rep = analyze(path, _model)
    return learned.vector(rep.findings), rep.risk


def main() -> None:
    t0 = time.time()
    docs = build()
    with ProcessPoolExecutor(initializer=_init) as ex:
        feats = list(ex.map(_features, [d[0] for d in docs], chunksize=8))
    rows = [(g, y, x, risk) for (_, g, y), (x, risk) in zip(docs, feats, strict=True)]
    train = [r for r in rows if not r[0].startswith("test-")]
    kits = sorted({g for g, y, _, _ in train if y})
    lines = ["# FraudLensDoc: learned second opinion", "",
             f"Training: fictional files, seed {SEED} ({len(train)} documents). Each kit below was "
             "judged by a model trained without it.", "",
             "| Forgery kit (never seen in training) | Rules | Learned |", "|---|---|---|"]
    tot_r = tot_l = n_all = 0
    for kit in kits:
        seen = [r for r in train if r[0] != kit]
        model = learned.train([r[2] for r in seen], [r[1] for r in seen])
        test = [r for r in train if r[0] == kit]
        p = model.predict_proba([r[2] for r in test])[:, 1]
        a, b = sum(r[3] >= 0.25 for r in test), int((p >= 0.5).sum())
        tot_r, tot_l, n_all = tot_r + a, tot_l + b, n_all + len(test)
        lines.append(f"| {kit} | {a}/{len(test)} | {b}/{len(test)} |")
    lines.append(f"| **All kits** | **{tot_r}/{n_all}** | **{tot_l}/{n_all}** |")
    final = learned.train([r[2] for r in train], [r[1] for r in train])
    lines += ["", "False alarms on FraudLensDoc-Bench's test split (never trained on):", "",
              "| Genuine files | Rules | Learned |", "|---|---|---|"]
    for group, label in (("test-genuine", "As downloaded"),
                         ("test-resaved", "Re-saved by a harmless program")):
        test = [r for r in rows if r[0] == group]
        p = final.predict_proba([r[2] for r in test])[:, 1]
        lines.append(f"| {label} | {sum(r[3] >= 0.25 for r in test)}/{len(test)} | "
                     f"{int((p >= 0.5).sum())}/{len(test)} |")
    lines += ["", f"Took {time.time() - t0:.0f}s."]
    learned.MODEL.parent.mkdir(exist_ok=True)
    final.save_model(str(learned.MODEL))
    text = "\n".join(lines) + "\n"
    print(text)
    (OUT / "learned.md").write_text(text, encoding="utf-8")


if __name__ == "__main__":
    main()
