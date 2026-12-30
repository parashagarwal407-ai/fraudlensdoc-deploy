"""Checks on the benchmark code, the setup files and the documents' commands and links."""

from __future__ import annotations

import ast
import importlib.util
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
README = (ROOT / "README.md").read_text(encoding="utf-8")
OUT = ROOT / "bench" / "out"
LIMITS = (ROOT / "docs" / "LIMITS.md").read_text()


def test_documented_commands_name_real_modules():
    modules = set(re.findall(r"python -m ([\w.]+)", README + LIMITS))
    assert {"bench.generate", "bench.evaluate", "bench.stress", "bench.learn"} <= modules
    for name in modules:
        assert importlib.util.find_spec(name) is not None, f"{name} is documented but missing"


def test_relative_links_and_listed_files_exist():
    for doc in (README, LIMITS):
        for target in re.findall(r"\]\((?!https?://|#)([^)#\s]+)", doc):
            base = ROOT if doc is README else ROOT / "docs"
            assert (base / target).exists(), f"broken link: {target}"
    for path in re.findall(r"`((?:bench|src|app|api)/[\w./]+\.(?:py|toml))`", README + LIMITS):
        assert (ROOT / path).exists(), f"{path} is mentioned but missing"


def test_install_steps_include_the_package_itself():
    # the benchmark scripts and `python -m doctrace.security.auth` import doctrace
    assert "pip install -r requirements.txt\npip install -e ." in README


def test_requirements_cover_every_third_party_import():
    """A package that happens to be on one laptop must not be needed by anyone else's."""
    pins = {re.split(r"[=<>]", line)[0].strip().lower().replace("_", "-")
            for line in (ROOT / "requirements.txt").read_text().splitlines()
            if line.strip() and not line.startswith("#")}
    other_name = {"cv2": "opencv-python", "rapidocr_onnxruntime": "rapidocr-onnxruntime"}
    comes_with = {"starlette": "fastapi", "anyio": "fastapi"}
    ours = {"doctrace", "bench", "api", "app", "conftest"}
    seen: set[str] = set()
    for folder in ("src", "api", "app", "bench", "tests"):
        for py in (ROOT / folder).rglob("*.py"):
            if OUT in py.parents:  # generated files and anyone's scratch scripts
                continue
            for node in ast.walk(ast.parse(py.read_text(encoding="utf-8"))):
                if isinstance(node, ast.Import):
                    seen |= {a.name.split(".")[0] for a in node.names}
                elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
                    seen.add(node.module.split(".")[0])
    needed = {other_name.get(n) or comes_with.get(n, n)
              for n in seen - ours - set(sys.stdlib_module_names)}
    assert needed <= pins, f"imported but not in requirements.txt: {sorted(needed - pins)}"
    run_or_loaded_by_others = {"httpx", "ruff", "uvicorn", "python-multipart", "onnxruntime"}
    assert pins - run_or_loaded_by_others <= needed, "listed but nothing imports it"


def test_documents_make_no_unmeasured_superlatives():
    for text in (README, LIMITS):
        assert not re.search(r"\b(world-first|first-ever|the only|only one|unique|"
                             r"state-of-the-art)\b", text, re.IGNORECASE)


def test_generate_is_reproducible(tmp_path, monkeypatch):
    from bench import generate

    runs = []
    for n in (1, 2):
        monkeypatch.setattr(generate, "OUT", tmp_path / f"run{n}")
        generate.main(seed=7, per_bank=2, stream_genuine=3)
        out = tmp_path / f"run{n}"
        runs.append({name: (out / name).read_text()
                     for name in ("manifest.csv", "stream.csv", "model.json")})
    assert runs[0] == runs[1]
    manifest = runs[0]["manifest.csv"].splitlines()
    assert len(manifest) > 1 and "genuine" in runs[0]["manifest.csv"]


def test_heldout_score_says_so_when_nothing_was_edited(tmp_path, monkeypatch):
    from bench import heldout

    (tmp_path / "answer_sheet.csv").write_text("file,page,line,date,old,new\n")
    monkeypatch.setattr(heldout, "DIR", tmp_path)
    monkeypatch.setattr(heldout.ProvenanceModel, "load", staticmethod(lambda path: None))
    heldout.score()
    text = (tmp_path / "results.md").read_text()
    assert "nothing to score" in text and "edited by hand" not in text
