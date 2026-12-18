"""Reviewer app and downloads: what the screen shows is what the files say, and a document can't
turn a download into a formula or inject markup into the page."""

from __future__ import annotations

import csv
import os
import random
import subprocess
import sys
from datetime import date
from pathlib import Path

import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

from bench.banks import BANKS, render_statement
from bench.people import make_account, make_person
from doctrace.casenote import case_note
from doctrace.export import (
    csv_safe,
    markdown_safe,
    statement_for,
    summary_row,
    to_csv_bytes,
)
from doctrace.pipeline import analyze

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "bench" / "out"


def test_csv_cells_that_start_like_formulas_become_text():
    for bad in ("=HYPERLINK(\"http://x\",\"y\")", "+1+1", "-2+3", "@SUM(1)", "\tx", "\rx"):
        assert csv_safe(bad) == "'" + bad
    for fine in ("Kaveri National Bank", "-", "", "A0001", 3, None, 0.5):
        assert csv_safe(fine) == fine
    df = pd.DataFrame([{"File": "=cmd.pdf", "Risk": 0.5, "Employer": "-"}])
    raw = to_csv_bytes(df)
    assert raw.startswith(b"\xef\xbb\xbf")  # Excel reads it as UTF-8
    rows = list(csv.reader(raw.decode("utf-8-sig").splitlines()))
    assert rows[1] == ["'=cmd.pdf", "0.5", "-"]


def test_text_from_a_document_is_shown_as_plain_words():
    out = markdown_safe("amount '<a href=\"x\">1,000</a>' *bold* $5 and $6 `x` _y_ ~z~")
    assert "<a" not in out and "&lt;a" in out
    for ch in "*$`_~":
        assert ch not in out.replace("\\" + ch, "")
    assert markdown_safe("Page 2, line 8: the balance ₹1,55,898.00 isn't right.") == (
        "Page 2, line 8: the balance ₹1,55,898.00 isn't right.")


def test_unreadable_file_has_no_risk_figure():
    rep = analyze(b"%PDF-1.4\nnot a pdf", None, name="broken.pdf")
    row = summary_row(rep)
    assert row["Suggested action"] == "Can't be opened"
    assert row["Risk"] is None  # 0.00 would look like a clean result


def test_payslip_is_matched_to_the_statement_that_received_its_pay(docs, tmp_path):
    rng = random.Random(99)  # another person's statement, uploaded first
    bank = BANKS["knb"]
    acct = make_account(rng, bank, make_person(rng, "X9"), date(2026, 7, 1))
    render_statement(bank, acct, tmp_path / "other.pdf", acct.end)
    other = analyze(tmp_path / "other.pdf", None)
    own = analyze(docs["genuine"], None)
    ps = analyze(docs["payslip"], None, name="payslip.pdf")
    assert ps.kind == "payslip" and other.statement and own.statement
    net = ps.payslip.values["net"]
    assert not any(t.credit is not None and abs(t.credit - net) <= 1 for t in other.statement.txns)
    assert statement_for(ps, [other, own]) is own
    assert statement_for(ps, [own, other]) is own
    # no statement received it (an inflated net pay): the first one, so the mismatch is reported
    inflated = analyze(docs["payslip_net_only"], None, name="p.pdf")
    assert statement_for(inflated, [other, own]) is other
    assert statement_for(ps, []) is None


def test_case_note_carries_the_ring_finding_shown_on_screen(docs):
    rep = analyze(docs["quickedit"], docs["model"], name="edited.pdf")
    plain = case_note(rep, "Kaveri National Bank")
    assert "Linked applications" not in plain
    ring = "Linked directly to 2 earlier application(s). Together they form a group of 3."
    note = case_note(rep, "Kaveri National Bank", ring)
    assert "## Linked applications" in note and ring in note


needs_demo = pytest.mark.skipif(not (OUT / "manifest.csv").exists(),
                                reason="run python -m bench.generate --seed 7 first")


def _samples_page() -> AppTest:
    """The Sample documents page on its own (st.navigation can't be driven by AppTest)."""
    src = (ROOT / "app" / "streamlit_app.py").read_text()
    head = src.split("\nif sign_in():")[0]
    head = head.replace("Path(__file__).resolve().parents[1]", f"Path({str(ROOT)!r})")
    return AppTest.from_string(head + "\npage_samples()\n", default_timeout=90)


def _sign_in_page(accounts: Path) -> AppTest:
    """Run the actual sign-in function without starting demo-data generation."""
    src = (ROOT / "app" / "streamlit_app.py").read_text(encoding="utf-8")
    start = src.index("def sign_in() -> bool:")
    marker = "\n\n# --"
    end = src.index(marker, start)
    function = src[start:end]
    script = (
        "from pathlib import Path\n"
        "import streamlit as st\n"
        "from doctrace.security.auth import Accounts\n"
        f"ACCOUNTS = Path({str(accounts)!r})\n\n"
        f"{function}\n\n"
        "if sign_in():\n"
        "    st.success('Reviewer interface available.')\n"
    )
    return AppTest.from_string(script, default_timeout=30)


def test_without_an_account_file_the_app_is_an_open_demo(tmp_path):
    at = _sign_in_page(tmp_path / "missing.json")
    at.session_state["user"] = "asha"  # signed in before the accounts were removed
    at.session_state["role"] = "lead"
    at.run()
    assert not at.exception and not at.error
    assert any("Reviewer interface available" in item.value for item in at.success)
    assert "user" not in at.session_state and "role" not in at.session_state


@pytest.mark.parametrize("stored", ["{}", "not json", "[]", '{"asha": {"role": "lead"}}'])
def test_an_empty_or_damaged_account_file_keeps_the_app_closed(tmp_path, stored):
    path = tmp_path / "accounts.json"
    path.write_text(stored, encoding="utf-8")
    at = _sign_in_page(path)
    at.session_state["user"] = "asha"
    at.session_state["role"] = "lead"
    at.run()
    assert not at.exception
    assert any("Reviewer access is unavailable" in item.value for item in at.error)
    assert not at.success
    assert "user" not in at.session_state and "role" not in at.session_state


def test_a_removed_account_is_signed_out(tmp_path):
    from doctrace.security.auth import Accounts

    path = tmp_path / "accounts.json"
    Accounts(path).add("asha", "a long password")
    Accounts(path).add("ravi", "another long password")
    at = _sign_in_page(path)
    at.session_state["user"] = "ghost"
    at.session_state["role"] = "lead"
    at.run()
    assert not at.success and "user" not in at.session_state


def test_sign_in_accepts_a_session_for_a_valid_provisioned_account(tmp_path):
    from doctrace.security.auth import Accounts

    path = tmp_path / "accounts.json"
    Accounts(path).add("asha", "a long password")
    at = _sign_in_page(path)
    at.session_state["user"] = "asha"
    at.session_state["role"] = "reviewer"
    at.run()
    assert not at.exception
    assert any("Reviewer interface available" in item.value for item in at.success)


def _sidebar(accounts: Path) -> AppTest:
    src = (ROOT / "app" / "streamlit_app.py").read_text(encoding="utf-8")
    start = src.index("def sidebar() -> None:")
    function = src[start:src.index("\n\n# --", start)]
    script = ("from pathlib import Path\nimport streamlit as st\n"
              f"ACCOUNTS = Path({str(accounts)!r})\n\n{function}\n\nsidebar()\n")
    return AppTest.from_string(script, default_timeout=30)


def test_signed_in_reviewers_can_sign_out(tmp_path):
    accounts = tmp_path / "accounts.json"
    accounts.write_text("{}", encoding="utf-8")
    at = _sidebar(accounts)
    at.session_state["user"], at.session_state["role"] = "asha", "lead"
    at.run()
    assert [b.label for b in at.sidebar.button] == ["Sign out"]
    at.sidebar.button[0].click().run()
    assert "user" not in at.session_state


def test_the_open_demo_says_so_and_has_nothing_to_sign_out_of(tmp_path):
    at = _sidebar(tmp_path / "missing.json").run()
    assert not at.sidebar.button
    assert any("Open demo" in c.value for c in at.sidebar.caption)


def test_demo_generation_timeout_is_reported_without_traceback(tmp_path, monkeypatch):
    src = (ROOT / "app" / "streamlit_app.py").read_text(encoding="utf-8")
    start = src.index("def ensure_demo_data() -> None:")
    end = src.index("\n\nensure_demo_data()", start)
    function = src[start:end]
    root = tmp_path
    out = root / "bench" / "out"
    out.mkdir(parents=True)
    (out / "manifest.csv").write_text("demo\n", encoding="utf-8")
    script = (
        "import subprocess\n"
        "import os\n"
        "import sys\n"
        "from pathlib import Path\n"
        "import streamlit as st\n"
        f"ROOT = Path({str(root)!r})\n"
        "OUT = ROOT / 'bench' / 'out'\n"
        f"{function}\n"
        "ensure_demo_data()\n"
    )
    calls = []

    def timeout(args, **kwargs):
        calls.append((args, kwargs))
        raise subprocess.TimeoutExpired(args, kwargs["timeout"])

    monkeypatch.setattr(subprocess, "run", timeout)
    from bench import bundle

    monkeypatch.setattr(bundle, "unpack", lambda *a, **k: False)  # no prebuilt copy
    at = AppTest.from_string(script, default_timeout=30).run()
    assert not at.exception
    assert any("Demo data could not be prepared" in item.value for item in at.error)
    assert calls[0][0][0] == sys.executable  # resolving it can leave the virtual environment
    assert str(root / "src") in calls[0][1]["env"]["PYTHONPATH"].split(os.pathsep)
    assert calls[0][1]["timeout"] == 900


@needs_demo
def test_sample_page_opens_on_the_page_with_the_evidence():
    at = _samples_page().run()
    assert not at.exception
    label = "Edited: white box over an amount, new amount typed on top"
    at.selectbox[0].select(label).run()
    assert not at.exception
    row = next(r for r in csv.DictReader(open(OUT / "manifest.csv"))
               if r["set"] == "edited" and r["split"] == "test" and r["kind"] == "overlay"
               and r["bank"] == "knb")
    page = next(s for s in at.selectbox if s.label == "Page")
    # an earlier sample's page choice must not carry over to this one
    assert page.value == int(row["page"]) and page.value != 0
