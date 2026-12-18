"""Stress test: scans, and forgeries designed to beat the file checks.

    python -m bench.stress          # needs bench.generate first; about 10 minutes
    python -m bench.stress --reuse  # check the same files again without making them

Everything is fictional (the test split of FraudLensDoc-Bench) and seeded. Attacks:
  scan            genuine statements printed and scanned: these should NOT be accused
  edit-then-scan  an edited file, printed and scanned, so every file trace is gone
  scan-patch      a genuine scan with one amount painted over and retyped
  scan-careful    the same, and every later balance on the page fixed too
  clone           rebuilt with the bank's exact software, fonts and layout; invented references
  perfect         amount and all later balances rewritten inside the file, byte-for-byte the
                  way the bank's software writes them. No file check can catch this.
"""

from __future__ import annotations

import csv
import random
import re
import shutil
import statistics
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import cv2
import numpy as np
import pymupdf

from bench.banks import BANKS, fmt_amount, render_statement
from bench.generate import OUT, STARTS
from bench.people import make_account, make_person
from doctrace import aa
from doctrace.money import parse_amount
from doctrace.parse.pdf import parse_pdf
from doctrace.parse.statement import parse_statement
from doctrace.pipeline import analyze
from doctrace.provenance.fingerprint import ProvenanceModel

DIR = OUT / "stress"
OPS = re.compile(rb"1 0 0 1 ([\d.]+) ([\d.]+) Tm\s*/(\w+) ([\d.]+) Tf \[<([0-9a-f]+)>\]TJ")


# ---------------------------------------------------------------------------- making scans
def to_scan(src: Path, dst: Path, seed: int, patch=None) -> None:
    """Print-and-scan simulation: slight tilt, blur, paper grain and JPEG compression."""
    rng = np.random.default_rng(seed)
    tilt = float(rng.uniform(-0.5, 0.5))
    out = pymupdf.open()
    with pymupdf.open(src) as doc:
        for n, page in enumerate(doc):
            pm = page.get_pixmap(dpi=170, alpha=False)
            img = np.frombuffer(pm.samples, np.uint8).reshape(pm.height, pm.width, 3).copy()
            turn = cv2.getRotationMatrix2D((pm.width / 2, pm.height / 2), tilt, 1)
            img = cv2.warpAffine(img, turn, (pm.width, pm.height), borderValue=(255,) * 3)
            img = cv2.GaussianBlur(img, (3, 3), 0.5).astype(float) * 0.95 + 6
            img = np.clip(img + rng.normal(0, 5, img.shape), 0, 255).astype(np.uint8)
            if patch:
                img = patch(img, n, page, turn)
            data = cv2.imencode(".jpg", img[:, :, ::-1], [cv2.IMWRITE_JPEG_QUALITY, 80])[1]
            new = out.new_page(width=page.rect.width, height=page.rect.height)
            new.insert_image(new.rect, stream=data.tobytes())
    dst.parent.mkdir(parents=True, exist_ok=True)
    out.save(dst)


def _retype_on_scan(img, rect, text: str, font: str, size: float, turn):
    """Paint a clean patch over a number on the scan and typeset a new one there."""
    k = 170 / 72
    width = pymupdf.get_text_length(text, fontname=font, fontsize=size)
    right = turn @ np.array([rect.x1 * k, (rect.y0 + rect.y1) / 2 * k, 1])
    w, h = int(max(rect.width, width) * k) + 8, int(rect.height * k) + 2
    tile = pymupdf.open()
    page = tile.new_page(width=w / k, height=h / k)
    page.insert_text((w / k - width - 1, h / k * 0.78), text, fontname=font, fontsize=size)
    pm = page.get_pixmap(dpi=170, alpha=False)
    patch = np.frombuffer(pm.samples, np.uint8).reshape(pm.height, pm.width, 3)
    patch = np.clip(patch.astype(float) * 0.95 + 6, 0, 255).astype(np.uint8)
    x, y = int(right[0] + 3 - pm.width), int(right[1] - pm.height / 2)
    img[y : y + pm.height, x : x + pm.width] = patch
    return img


def patch_scan(src: Path, dst: Path, seed: int, careful: bool) -> dict:
    rng = random.Random(seed)
    bank = BANKS[src.parent.name]
    st = parse_statement(parse_pdf(src))
    t = rng.choice([t for t in st.txns if t.credit and t.page == 0] or st.txns)
    old = t.credit or t.debit
    new = round(old * rng.choice([2, 3]))
    todo = [(t.page, t.amount_bbox, new)]
    if careful:
        delta = new - old if t.credit else old - new
        todo += [(x.page, x.balance_bbox, x.balance + delta) for x in st.txns
                 if x.index >= t.index]

    def patch(img, n, _page, turn):
        for page_no, box, value in todo:
            if page_no == n:
                img = _retype_on_scan(img, pymupdf.Rect(box), fmt_amount(value, bank),
                                      bank.font, bank.size, turn)
        return img

    to_scan(src, dst, seed, patch)
    return {"old": old, "new": new}


# ---------------------------------------------------------------------------- perfect edit
def perfect_edit(src: Path, dst: Path, seed: int) -> dict | None:
    """Rewrite numbers inside the page's own drawing commands.

    Nothing is added or moved in the file's order: same font, same streams, same metadata and
    same protection, with the sums fixed. The result is what the bank's software would have
    written for a different salary.
    """
    rng = random.Random(seed)
    bank = BANKS[src.parent.name]
    st = parse_statement(parse_pdf(src))
    salaries = [t for t in st.txns if t.credit and "SALAR" in t.narration]
    if len(salaries) < 2:
        return None
    factor = rng.choice([1.5, 2.0])
    doc = pymupdf.open(src)
    runs = []
    for p, page in enumerate(doc):
        for xref in page.get_contents():
            m = OPS.search(doc.xref_stream(xref))
            if m:
                runs.append((p, float(m.group(1)), float(m.group(2)), xref, m,
                             bytes.fromhex(m.group(5).decode()).decode("latin-1")))
    raised = {t.index: round(t.credit * factor) - t.credit for t in salaries}  # every month
    for t in st.txns:
        shift = sum(d for i, d in raised.items() if i <= t.index)
        if not shift:
            continue
        edits = [(t.balance_bbox, t.balance_text, t.balance + shift)]
        if t.index in raised:
            edits.append((t.amount_bbox, t.amount_text, t.credit + raised[t.index]))
        height = doc[t.page].rect.height
        for box, text, value in edits:
            run = next(r for r in runs if r[0] == t.page and r[5] == text
                       and abs(r[1] - box[0]) < 1 and box[1] - 1 < height - r[2] < box[3] + 1)
            _rewrite(doc, run, fmt_amount(value, bank), bank.size)
    total = sum(raised.values())
    closing = [r for r in runs if parse_amount(r[5]) is not None
               and st.closing_balance is not None
               and r[5] == fmt_amount(st.closing_balance, bank) and r[0] == len(doc) - 1]
    _rewrite(doc, closing[-1], fmt_amount(st.closing_balance + total, bank), bank.size)
    dst.parent.mkdir(parents=True, exist_ok=True)
    doc.save(dst, garbage=0, deflate=True, encryption=pymupdf.PDF_ENCRYPT_KEEP,
             use_objstms=int(bank.objstms))
    doc.close()
    return {"old": salaries[0].credit, "new": salaries[0].credit + raised[salaries[0].index]}


def _rewrite(doc, run, text: str, size: float) -> None:
    _, x, _, xref, m, old = run
    font = m.group(3).decode()
    shift = (pymupdf.get_text_length(text, fontname=font, fontsize=size)
             - pymupdf.get_text_length(old, fontname=font, fontsize=size))
    data = doc.xref_stream(xref)
    data = data.replace(m.group(0), m.group(0)
                        .replace(m.group(1), f"{x - shift:.6g}".encode(), 1)
                        .replace(m.group(5), text.encode("latin-1").hex().encode(), 1))
    doc.update_stream(xref, data)


# ---------------------------------------------------------------------------- run
PER_ATTACK = 20


def build(per_attack: int = PER_ATTACK) -> list[dict]:
    if DIR.exists():
        shutil.rmtree(DIR)
    with open(OUT / "manifest.csv", encoding="utf-8") as fh:
        man = [r for r in csv.DictReader(fh) if r["split"] == "test"]
    genuine = [r for r in man if r["set"] == "genuine"]
    edited = [r for r in man if r["set"] == "edited"]
    rng = random.Random(77)
    cases: list[dict] = []

    def add(attack: str, path: Path, truth: str = "") -> None:
        cases.append({"attack": attack, "file": str(path), "truth": truth})

    for i, r in enumerate(genuine):
        dst = DIR / "scan" / r["bank"] / f"{i:02d}.pdf"
        to_scan(OUT / r["file"], dst, i)
        add("scan", dst, r["file"])
    for i, r in enumerate(rng.sample(edited, per_attack)):
        dst = DIR / "edit-then-scan" / r["bank"] / f"{i:02d}-{r['kind']}.pdf"
        to_scan(OUT / r["file"], dst, 100 + i)
        add(f"edit-then-scan:{r['kind']}", dst, r["pair"])
    for careful, name in ((False, "scan-patch"), (True, "scan-careful")):
        for i, r in enumerate(rng.sample(genuine, per_attack)):
            dst = DIR / name / r["bank"] / f"{i:02d}.pdf"
            patch_scan(OUT / r["file"], dst, 200 + i + 50 * careful, careful)
            add(name, dst, r["file"])
    for i in range(per_attack):
        bank = BANKS[list(BANKS)[i % 3]]
        acct = make_account(rng, bank, make_person(rng, f"C{i}"), rng.choice(STARTS),
                            dated_refs=False)
        dst = DIR / "clone" / bank.key / f"{i:02d}.pdf"
        dst.parent.mkdir(parents=True, exist_ok=True)
        render_statement(bank, acct, dst, created=acct.end)
        add("clone", dst)
    for i, r in enumerate(rng.sample(genuine, per_attack)):
        dst = DIR / "perfect" / r["bank"] / f"{i:02d}.pdf"
        if perfect_edit(OUT / r["file"], dst, 300 + i):
            add("perfect", dst, r["file"])
    return cases


_model = None


def _init() -> None:
    global _model
    _model = ProvenanceModel.load(OUT / "model.json")


def check(case: dict) -> dict:
    rep = analyze(case["file"], _model)
    res = {**case, "action": rep.action, "risk": rep.risk, "seconds": rep.seconds,
           "rows": len(rep.statement.txns) if rep.statement else 0,
           "checks": sorted({f.check_id for f in rep.findings if f.severity >= 0.2})}
    if case["truth"]:
        truth = parse_statement(parse_pdf(OUT / case["truth"]))
        res["true_rows"] = len(truth.txns)
        same = {(t.date, t.debit, t.credit, t.balance) for t in truth.txns}
        res["exact"] = sum((t.date, t.debit, t.credit, t.balance) in same
                           for t in (rep.statement.txns if rep.statement else []))
        res["aa"] = aa.verify(rep, aa.load(aa.dump(truth))).bank_check
    return res


def main(reuse: bool = False) -> None:
    t0 = time.time()
    if reuse:
        with open(OUT / "stress.csv", encoding="utf-8") as fh:
            cases = [{k: r[k] for k in ("attack", "file", "truth")} for r in csv.DictReader(fh)]
    else:
        cases = build()
    with ProcessPoolExecutor(max_workers=3, initializer=_init) as ex:
        res = list(ex.map(check, cases))
    lines = ["# FraudLensDoc: stress test", "",
             "Data: fictional banks (FraudLensDoc-Bench v0.2 test split, seeded). Scans are "
             "simulated (tilt, blur, paper grain, JPEG). The Account Aggregator (AA) response is "
             "simulated from the untouched original.", "",
             "| Attack | Accused (review or hold) | Stopped (not 'Continue') | Caught by the AA "
             "comparison |", "|---|---|---|---|"]
    names = {"scan": "Genuine, printed and scanned (should not be accused)",
             "edit-then-scan:overlay": "White-box edit, then printed and scanned",
             "edit-then-scan:redact": "Retyped edit, then printed and scanned",
             "edit-then-scan:careful": "Careful edit (sums fixed), then printed and scanned",
             "scan-patch": "Number painted onto a scan",
             "scan-careful": "Number painted onto a scan, later balances fixed",
             "clone": "Rebuilt with the bank's exact software, invented references",
             "perfect": "Perfect edit inside the file, sums fixed, every month raised"}
    for key, label in names.items():
        rows = [r for r in res if r["attack"] == key]
        if not rows:
            continue
        n = len(rows)
        accused = sum(r["action"] in ("manual_review", "hold") for r in rows)
        stopped = sum(r["action"] != "continue" for r in rows)
        with_aa = [r for r in rows if "aa" in r]
        caught = f"{sum(r['aa'] == 'differs' for r in with_aa)}/{len(with_aa)}" if with_aa else "-"
        lines.append(f"| {label} | {accused}/{n} | {stopped}/{n} | {caught} |")
    perfect = sum(r["attack"] == "perfect" for r in res)
    lines += ["", f"The perfect edit could be made on {perfect} of {PER_ATTACK} sampled "
              "statements; the others had fewer than two salary credits and were skipped."]
    scans = [r for r in res if r["attack"] == "scan"]
    got, want = sum(r["exact"] for r in scans), sum(r["true_rows"] for r in scans)
    secs = [r["seconds"] for r in res if "scan" in r["attack"]]
    lines += ["", f"Reading scans: {got} of {want} rows ({100 * got / want:.1f}%) read with the "
              f"right date, amount and balance. Time per scan: median "
              f"{statistics.median(secs):.1f}s, slowest {max(secs):.1f}s "
              "(3 scans at once on a laptop).",
              "", f"The stress test took {time.time() - t0:.0f}s."]
    text = "\n".join(lines) + "\n"
    print(text)
    (OUT / "stress.md").write_text(text, encoding="utf-8")
    with open(OUT / "stress.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, ["attack", "file", "truth", "action", "risk", "seconds", "rows",
                                "true_rows", "exact", "aa", "checks"])
        w.writeheader()
        w.writerows(res)


if __name__ == "__main__":
    main(reuse="--reuse" in sys.argv)
