"""The prebuilt demo data: unpacked only when the code that made it is unchanged."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest

from bench import bundle


def fake_out(folder: Path) -> Path:
    """A tiny benchmark folder with the files the bundle takes."""
    (folder / "genuine").mkdir(parents=True)
    (folder / "stream").mkdir()
    rows = [("genuine/a.pdf", "genuine", "nfb", "test", ""), ("genuine/b.pdf", "genuine", "nfb",
                                                                "train", "")]
    (folder / "manifest.csv").write_text(
        "file,set,bank,split,kind,pair\n" + "".join(f"{f},{s},{b},{sp},,{p}\n"
                                                     for f, s, b, sp, p in rows),
        encoding="utf-8")
    (folder / "stream.csv").write_text("doc,truth\nstream/r.pdf,ring-clean\n", encoding="utf-8")
    for name in ("genuine/a.pdf", "genuine/b.pdf", "stream/r.pdf"):
        (folder / name).write_bytes(b"%PDF-1.7 fictional " + name.encode())
    (folder / "analysis.json").write_text(json.dumps({"stream/r.pdf": {}}), encoding="utf-8")
    (folder / "model.json").write_text("{}", encoding="utf-8")
    (folder / "results.md").write_text("# Results ₹\n", encoding="utf-8")
    return folder


def test_unpacks_what_the_app_opens(tmp_path):
    zipped = bundle.build(fake_out(tmp_path / "out"), tmp_path / "demo.zip")
    target = tmp_path / "fresh"
    assert bundle.unpack(target, zipped)
    assert (target / "genuine" / "a.pdf").exists() and (target / "stream" / "r.pdf").exists()
    assert not (target / "genuine" / "b.pdf").exists()  # training documents aren't opened
    assert (target / "results.md").read_text(encoding="utf-8") == "# Results ₹\n"


def test_a_bundle_from_other_code_is_not_used(tmp_path, monkeypatch):
    zipped = bundle.build(fake_out(tmp_path / "out"), tmp_path / "demo.zip")
    monkeypatch.setattr(bundle, "code_fingerprint", lambda root=bundle.ROOT: "changed")
    assert not bundle.unpack(tmp_path / "fresh", zipped)
    assert not (tmp_path / "fresh").exists()


@pytest.mark.parametrize("name", ["../outside.txt", "/etc/outside.txt"])
def test_a_bundle_that_writes_outside_its_folder_is_refused(tmp_path, name):
    zipped = tmp_path / "demo.zip"
    with zipfile.ZipFile(zipped, "w") as z:
        z.writestr(bundle.FINGERPRINT, bundle.code_fingerprint())
        z.writestr(name, "x")
    assert not bundle.unpack(tmp_path / "fresh", zipped)
    assert not (tmp_path / "outside.txt").exists()


def test_the_fingerprint_follows_the_checks_not_sign_in_or_line_endings(tmp_path):
    for rel in ("bench/generate.py", "src/doctrace/checks/x.py", "src/doctrace/security/auth.py"):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_bytes(b"a = 1\nb = 2\n")
    before = bundle.code_fingerprint(tmp_path)
    (tmp_path / "src/doctrace/security/auth.py").write_bytes(b"changed = True\n")
    (tmp_path / "bench/generate.py").write_bytes(b"a = 1\r\nb = 2\r\n")  # a Windows checkout
    assert bundle.code_fingerprint(tmp_path) == before
    (tmp_path / "src/doctrace/checks/x.py").write_bytes(b"a = 2\nb = 2\n")
    assert bundle.code_fingerprint(tmp_path) != before


def test_the_bundle_in_the_repository_matches_the_code():
    """Without this, the hosted app quietly goes back to building the data on every start."""
    assert bundle.BUNDLE.exists()
    with zipfile.ZipFile(bundle.BUNDLE) as z:
        made_by = z.read(bundle.FINGERPRINT).decode().strip()
    assert made_by == bundle.code_fingerprint(), (
        "The benchmark or the checks changed since bench/demo_data.zip was made. Run: "
        "python -m bench.generate --seed 7 && python -m bench.evaluate && python -m bench.bundle")
