"""Date-coded references, scans, Account Aggregator comparison, sign-in, log, notes, API."""

from __future__ import annotations

import base64
import json
import random
from dataclasses import replace
from datetime import date

import pytest

from bench.banks import BANKS, render_statement
from bench.people import make_account, make_person
from bench.stress import patch_scan, perfect_edit, to_scan
from doctrace import aa
from doctrace.casenote import case_note
from doctrace.checks import formats, income, timestamps
from doctrace.finding import Finding
from doctrace.parse import ocr
from doctrace.parse.pdf import parse_pdf
from doctrace.parse.statement import parse_statement
from doctrace.pipeline import analyze
from doctrace.score.combiner import combine
from doctrace.security.audit import AuditLog
from doctrace.security.auth import Accounts, totp

needs_ocr = pytest.mark.skipif(ocr.engine() is None, reason="OCR not installed")


def ids(findings):
    return {f.check_id for f in findings}


@pytest.fixture(scope="module")
def knb(docs):
    """The genuine statement in a folder named after its bank, as the benchmark keeps it."""
    path = docs["dir"] / "knb" / "genuine.pdf"
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(docs["genuine"].read_bytes())
    return path


def test_dated_references_pass_and_a_moved_row_is_caught(docs):
    st = parse_statement(parse_pdf(docs["genuine"]))
    assert timestamps.run(st) == []
    t = next(t for t in st.txns if "NEFT/" in t.narration)
    t.date = date(t.date.year, t.date.month, 20)
    f = timestamps.run(st)
    assert ids(f) == {"integrity.reference_date"} and f[0].evidence["line"] == t.line


def test_invented_references_are_caught(tmp_path):
    rng = random.Random(3)
    bank = BANKS["shb"]
    acct = make_account(rng, bank, make_person(rng, "X"), date(2026, 7, 1), dated_refs=False)
    render_statement(bank, acct, tmp_path / "x.pdf", acct.end)
    st = parse_statement(parse_pdf(tmp_path / "x.pdf"))
    assert "integrity.reference_pattern" in ids(timestamps.run(st))


def test_ifsc_registry():
    bank, branches = next(iter(formats._registry().items()))
    assert formats.ifsc_exists(f"{bank}0{min(branches)}")
    assert not formats.ifsc_exists(f"{bank}0ZZZZZ9")


def test_income_jump(docs):
    st = parse_statement(parse_pdf(docs["genuine"]))
    assert income.run(st) == []
    income.read(st).credits[-1].credit *= 2
    assert ids(income.run(st)) == {"integrity.income_jump"}


def test_wrapper_evidence_alone_never_accuses():
    f = [Finding(c, "provenance", 0.9, "") for c in
         ("provenance.producer", "provenance.encryption", "provenance.creator")]
    assert combine(f).wrapper_only and combine(f).risk <= 0.5
    with_content = combine([*f, Finding("integrity.running_balance", "integrity", 0.9, "")])
    assert not with_content.wrapper_only and with_content.risk > 0.9


def test_perfect_edit_beats_the_file_checks_but_not_the_bank_record(docs, knb, tmp_path):
    assert perfect_edit(knb, tmp_path / "p.pdf", 1)
    rep = analyze(tmp_path / "p.pdf", docs["model"])
    assert rep.action == "continue"  # an honest limit: the file alone can't show it
    truth = aa.load(aa.dump(parse_statement(parse_pdf(knb))))
    checked = aa.verify(rep, truth)
    assert checked.action == "hold" and "bank.amount_differs" in ids(checked.findings)
    clean = aa.verify(analyze(knb, docs["model"]), truth)
    assert clean.bank_check == "matches" and clean.action == "continue"


def test_aa_finds_a_removed_row(docs, knb):
    rep = analyze(knb, docs["model"])
    bank = aa.load(aa.dump(rep.statement))
    short = replace(rep.statement, txns=rep.statement.txns[:5] + rep.statement.txns[6:])
    assert "bank.row_missing" in ids(aa.compare(short, bank))
    other = [replace(b, amount=b.amount + 1) for b in bank]
    assert aa.verify(rep, other).bank_check == "other account"
    with pytest.raises(ValueError):
        aa.load('{"hello": 1}')


@needs_ocr
def test_scan_is_read_and_not_accused(docs, knb, tmp_path):
    to_scan(knb, tmp_path / "s.pdf", 1)
    rep = analyze(tmp_path / "s.pdf", docs["model"])
    real = parse_statement(parse_pdf(knb))
    assert len(rep.statement.txns) >= 0.95 * len(real.txns)
    assert rep.action == "aa_step_up" and ids(rep.findings) == {"integrity.scan_origin"}


@needs_ocr
def test_number_pasted_on_a_scan_is_caught(docs, knb, tmp_path):
    patch_scan(knb, tmp_path / "s.pdf", 5, careful=False)
    rep = analyze(tmp_path / "s.pdf", docs["model"])
    assert rep.action in ("manual_review", "hold")


def test_totp_matches_rfc_6238():
    secret = base64.b32encode(b"12345678901234567890").decode()
    for at, want in ((59, "94287082"), (1111111109, "07081804"), (20000000000, "65353130")):
        assert totp(secret, at, digits=8) == want


def test_sign_in_needs_both_factors_and_codes_work_once(tmp_path):
    acc = Accounts(tmp_path / "a.json")
    secret = acc.add("asha", "a long password", "lead")
    now = 1_800_000_000.0
    code = totp(secret, now)
    assert acc.sign_in("asha", "wrong password", code, now) is None
    assert acc.sign_in("asha", "a long password", "000000", now) is None
    assert acc.sign_in("asha", "a long password", code, now) == "lead"
    assert acc.sign_in("asha", "a long password", code, now) is None  # replayed code
    assert "a long password" not in (tmp_path / "a.json").read_text()
    for _ in range(5):
        acc.sign_in("asha", "x", "1", now + 60)
    assert acc.sign_in("asha", "a long password", totp(secret, now + 90), now + 90) is None


def test_audit_log_shows_tampering(tmp_path):
    log = AuditLog(tmp_path / "log.jsonl")
    for d in ("hold", "continue", "hold"):
        log.record("asha", "ab" * 32, "hold", d)
    assert log.verify() is None
    rows = log.path.read_text().splitlines()
    rows[1] = json.dumps({**json.loads(rows[1]), "decision": "hold"})
    log.path.write_text("\n".join(rows) + "\n")
    assert log.verify() == 2


def test_case_note_cites_every_reason(docs):
    rep = analyze(docs["quickedit"], docs["model"])
    evidence = case_note(rep).split("## Evidence")[1].split("## Next steps")[0]
    lines = [x for x in evidence.splitlines() if x.strip()]
    assert lines and all("[F" in x for x in lines)


def test_api(docs, monkeypatch):
    testclient = pytest.importorskip("fastapi.testclient")
    from api.main import app

    client = testclient.TestClient(app)
    files = {"file": ("s.pdf", docs["quickedit"].read_bytes(), "application/pdf")}
    monkeypatch.delenv("FRAUDLENS_API_KEY", raising=False)
    assert client.post("/v1/check", files=files).status_code == 401
    monkeypatch.setenv("FRAUDLENS_API_KEY", "k" * 20)
    assert client.post("/v1/check", files=files).status_code == 401
    r = client.post("/v1/check", files=files, headers={"X-API-Key": "k" * 20})
    assert r.status_code == 200 and r.json()["findings"] and "[F1" in r.json()["case_note"]

def test_audit_checkpoint_initializes_from_intact_log(tmp_path):
    log = AuditLog(
        tmp_path / "log.jsonl",
        tmp_path / "checkpoint.json",
    )
    log.record("asha", "ab" * 32, "hold", "hold")

    assert log.verify() is None
    assert log.verify_checkpoint() is None

    log.initialize_checkpoint()

    assert log.verify_checkpoint() is True


def test_audit_checkpoint_detects_log_tampering(tmp_path):
    log = AuditLog(
        tmp_path / "log.jsonl",
        tmp_path / "checkpoint.json",
    )
    log.record("asha", "ab" * 32, "hold", "hold")
    log.initialize_checkpoint()

    rows = log.path.read_text(encoding="utf-8").splitlines()
    entry = json.loads(rows[0])
    entry["decision"] = "continue"
    rows[0] = json.dumps(entry)
    log.path.write_text("\n".join(rows) + "\n", encoding="utf-8")

    assert log.verify() == 1
    assert log.verify_checkpoint() is False


def test_audit_checkpoint_updates_after_new_decision(tmp_path):
    log = AuditLog(
        tmp_path / "log.jsonl",
        tmp_path / "checkpoint.json",
    )
    log.record("asha", "ab" * 32, "hold", "hold")
    log.initialize_checkpoint()

    log.record("asha", "cd" * 32, "continue", "continue")

    assert log.verify() is None
    assert log.verify_checkpoint() is True
    assert len(log.entries()) == 2


def test_audit_checkpoint_refuses_overwrite(tmp_path):
    log = AuditLog(
        tmp_path / "log.jsonl",
        tmp_path / "checkpoint.json",
    )
    log.record("asha", "ab" * 32, "hold", "hold")
    log.initialize_checkpoint()

    with pytest.raises(FileExistsError):
        log.initialize_checkpoint()
