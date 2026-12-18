"""A prebuilt copy of the fictional demo data the reviewer app opens.

A fresh host (Streamlit Community Cloud after every restart, or a new clone) otherwise rebuilds
the whole benchmark before the first page shows: about 95 s on a laptop, minutes on a small cloud
machine. The bundle holds only what the app opens (the summary files and a few dozen fictional
PDFs), plus a fingerprint of the code that made them. The app unpacks it only while that code is
unchanged; after any change to the benchmark or the checks it builds the data as before.

    python -m bench.generate --seed 7 && python -m bench.evaluate   # fresh data
    python -m bench.bundle                                          # -> bench/demo_data.zip
"""

from __future__ import annotations

import csv
import hashlib
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "bench" / "out"
BUNDLE = ROOT / "bench" / "demo_data.zip"
SUMMARY = ("manifest.csv", "stream.csv", "analysis.json", "model.json", "results.md")
OPTIONAL = ("stress.md", "learned.md")  # from bench.stress and bench.learn, shown if present
FINGERPRINT = "code_fingerprint.txt"
CHALLENGE = 6  # statements the Live challenge hands out


def code_fingerprint(root: Path = ROOT) -> str:
    """SHA-256 of the code that makes the demo data: the benchmark and the checks. Sign-in and
    the decision log don't change the data, so they are left out. Line endings are evened out,
    so a Windows checkout gives the same fingerprint."""
    digest = hashlib.sha256()
    files = [*(root / "bench").glob("*.py"), *(root / "src" / "doctrace").rglob("*.py")]
    for f in sorted(files):
        rel = f.relative_to(root).as_posix()
        if rel == "bench/bundle.py" or rel.startswith("src/doctrace/security/"):
            continue
        digest.update(rel.encode() + b"\0" + f.read_bytes().replace(b"\r\n", b"\n") + b"\0")
    return digest.hexdigest()


def chosen(out: Path = OUT) -> list[str]:
    """The documents the app can open: the first test document of each kind and bank (the
    samples page), the Live challenge statements, the statements payslips are checked against,
    and the first application of each kind in the simulated stream (the ring sample)."""
    with open(out / "manifest.csv", encoding="utf-8") as fh:
        rows = [r for r in csv.DictReader(fh) if r["split"] == "test"]
    with open(out / "stream.csv", encoding="utf-8") as fh:
        stream = list(csv.DictReader(fh))
    first: dict[tuple, dict] = {}
    for r in rows:
        first.setdefault((r["set"], r["kind"], r["bank"]), r)
    picked = list(first.values())
    picked += [r for r in rows if r["set"] == "genuine" and r["bank"] == "nfb"][:CHALLENGE]
    names = [r["file"] for r in picked] + [r["pair"] for r in picked if r["pair"]]
    seen: dict[str, dict] = {}
    for a in stream:
        seen.setdefault(a["truth"], a)
    names += [a["doc"] for a in seen.values()]
    return sorted(set(names))


def build(out: Path = OUT, dest: Path = BUNDLE) -> Path:
    missing = [n for n in SUMMARY if not (out / n).exists()]
    if missing:
        raise SystemExit(f"Missing {', '.join(missing)}: run bench.generate and bench.evaluate.")
    names = [*SUMMARY, *(n for n in OPTIONAL if (out / n).exists()), *chosen(out)]
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        z.writestr(FINGERPRINT, code_fingerprint() + "\n")
        for name in names:
            # a fixed date keeps the bundle the same when the data is
            info = zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(info, (out / name).read_bytes())
    return dest


def unpack(out: Path = OUT, src: Path = BUNDLE) -> bool:
    """Unpack the bundle if it was made by the code as it is now. False if there's no bundle or
    the code has changed since, so the caller builds the data instead."""
    if not src.exists():
        return False
    try:
        with zipfile.ZipFile(src) as z:
            if z.read(FINGERPRINT).decode().strip() != code_fingerprint():
                return False
            names = [n for n in z.namelist() if n != FINGERPRINT]
            if any(n.startswith("/") or ".." in Path(n).parts for n in names):
                return False
            out.mkdir(parents=True, exist_ok=True)
            # summary files last, so a half-unpacked folder never looks finished
            for name in sorted(names, key=lambda n: n == "analysis.json"):
                z.extract(name, out)
    except (OSError, KeyError, zipfile.BadZipFile):
        return False
    return True


if __name__ == "__main__":
    path = build()
    with zipfile.ZipFile(path) as z:
        count = len(z.namelist()) - 1
    print(f"{path.relative_to(ROOT)}: {count} files, {path.stat().st_size / 1e6:.1f} MB")
