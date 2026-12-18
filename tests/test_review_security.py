"""Sign-in, decision log, API limits and bank-record comparison: cases found in a review."""

from __future__ import annotations

import copy
import json
import logging
import os
import pickle
import random
import stat
import struct
import subprocess
import sys
import threading
import time
import zlib
from dataclasses import replace
from pathlib import Path

import pymupdf
import pytest

from bench import tamper
from bench.stress import patch_scan, to_scan
from doctrace import aa
from doctrace.finding import Finding
from doctrace.parse import ocr
from doctrace.parse.pdf import parse_pdf
from doctrace.parse.statement import parse_statement
from doctrace.pipeline import analyze
from doctrace.security import auth
from doctrace.security.audit import (
    FOLDER_SETTING,
    AuditLog,
    LogChanged,
    checkpoint_folder,
    checkpoint_for,
)
from doctrace.security.auth import Accounts, totp

ROOT = Path(__file__).resolve().parents[1]
os.environ.setdefault("ORT_DISABLE_TELEMETRY", "1")  # before any test loads the OCR engine
needs_ocr = pytest.mark.skipif(ocr.engine() is None, reason="OCR not installed")
PASSWORD = "a long password"


def together(n: int, work) -> list:
    """Run work(i) in n threads that start at the same moment."""
    start, out = threading.Barrier(n), []

    def go(i: int) -> None:
        start.wait()
        try:
            out.append(work(i))
        except Exception as exc:  # noqa: BLE001 - the test looks at what came back
            out.append(exc)

    threads = [threading.Thread(target=go, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return out


# ---------------------------------------------------------------------------- sign-in
def test_parallel_guesses_still_lock_the_account(tmp_path):
    path = tmp_path / "a.json"
    secret = Accounts(path).add("asha", PASSWORD)
    visitors = [Accounts(path) for _ in range(12)]  # each browser session loads the file itself
    assert together(12, lambda i: visitors[i].sign_in("asha", "wrong", "000000")) == [None] * 12
    assert Accounts(path).sign_in("asha", PASSWORD, totp(secret)) is None


def test_one_code_signs_in_once_even_in_parallel(tmp_path):
    path = tmp_path / "a.json"
    now = time.time()
    code = totp(Accounts(path).add("asha", PASSWORD), now)
    visitors = [Accounts(path) for _ in range(8)]
    got = together(8, lambda i: visitors[i].sign_in("asha", PASSWORD, code, now))
    assert sorted(got, key=str) == [None] * 7 + ["reviewer"]


def test_someone_elses_sign_in_does_not_undo_a_lock(tmp_path):
    path = tmp_path / "a.json"
    Accounts(path).add("asha", PASSWORD)
    Accounts(path).add("ben", PASSWORD)
    early = Accounts(path)
    for _ in range(5):
        Accounts(path).sign_in("asha", "wrong", "000000")
    early.sign_in("ben", "wrong", "000000")
    assert Accounts(path).users["asha"]["locked_until"] > time.time()


def test_accounts_added_together_are_all_kept(tmp_path):
    admins = [Accounts(tmp_path / "a.json") for _ in range(6)]
    together(6, lambda i: admins[i].add(f"user{i}", PASSWORD))
    assert len(Accounts(tmp_path / "a.json").users) == 6


def test_accounts_added_from_separate_processes_are_all_kept(tmp_path):
    path = tmp_path / "accounts.json"
    code = (
        "import sys; from doctrace.security.auth import Accounts; "
        "Accounts(sys.argv[1]).add(sys.argv[2], 'a long password')"
    )
    env = {
        **os.environ,
        "PYTHONPATH": f"{ROOT / 'src'}{os.pathsep}{ROOT}",
    }
    processes = [
        subprocess.Popen(
            [sys.executable, "-c", code, str(path), f"user{i}"],
            cwd=ROOT,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for i in range(4)
    ]
    for process in processes:
        _, error = process.communicate(timeout=90)
        assert process.returncode == 0, error
    assert len(Accounts(path).users) == 4


def test_unknown_locked_and_wrong_do_the_same_work(tmp_path, monkeypatch):
    path = tmp_path / "a.json"
    Accounts(path).add("asha", PASSWORD)
    work = []
    real_hash, real_save = auth.hash_password, Accounts._save
    monkeypatch.setattr(auth, "hash_password", lambda *a: work.append("hash") or real_hash(*a))
    monkeypatch.setattr(Accounts, "_save", lambda self: work.append("save") or real_save(self))

    def cost(user: str) -> list[str]:
        work.clear()
        assert Accounts(path).sign_in(user, "wrong", "000000") is None
        return list(work)

    wrong = cost("asha")
    unknown = cost("nobody")
    for _ in range(4):
        cost("asha")
    locked = cost("asha")
    assert wrong == unknown == locked == ["hash", "save"]


@pytest.mark.parametrize("code", ["１２３４５６", "12é456", ""])
def test_a_code_in_other_characters_is_just_wrong(tmp_path, code):
    path = tmp_path / "a.json"
    Accounts(path).add("asha", PASSWORD)
    assert Accounts(path).sign_in("asha", PASSWORD, code) is None
    assert Accounts(path).users["asha"]["fails"] == 1


def test_names_the_app_could_never_match_are_refused_or_tidied(tmp_path):
    acc = Accounts(tmp_path / "a.json")
    with pytest.raises(ValueError):
        acc.add("   ", PASSWORD)
    secret = acc.add(" asha ", PASSWORD)
    assert acc.sign_in("asha", PASSWORD, totp(secret)) == "reviewer"


def test_missing_account_file_cannot_authenticate_or_be_provisioned_for_access(tmp_path):
    path = tmp_path / "missing.json"
    assert Accounts(path).sign_in("asha", PASSWORD, "000000") is None
    with pytest.raises(FileNotFoundError):
        Accounts.require_provisioned(path)
    assert not path.exists()


def test_unreadable_account_file_is_rejected(tmp_path, monkeypatch):
    path = tmp_path / "accounts.json"
    Accounts(path).add("asha", PASSWORD)
    read_text = Path.read_text

    def deny_read(self, *args, **kwargs):
        if self == path:
            raise PermissionError("test permission failure")
        return read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", deny_read)
    with pytest.raises(PermissionError):
        Accounts.require_provisioned(path)


@pytest.mark.parametrize("contents", [
    "",
    "not json",
    "[]",
    "null",
    "{}",
    '{"asha": []}',
    '{"asha": {"password": "bad", "secret": "bad", "role": "admin", '
    '"last_step": 0, "fails": 0, "locked_until": 0}}',
])
def test_malformed_empty_and_invalid_account_stores_are_rejected(tmp_path, contents):
    path = tmp_path / "accounts.json"
    path.write_text(contents, encoding="utf-8")
    with pytest.raises(ValueError):
        Accounts.require_provisioned(path)


def test_valid_account_store_authenticates_and_rejects_wrong_credentials(tmp_path):
    path = tmp_path / "accounts.json"
    secret = Accounts(path).add("asha", PASSWORD)
    accounts = Accounts.require_provisioned(path)
    assert accounts.sign_in("asha", PASSWORD, totp(secret)) == "reviewer"
    assert Accounts.require_provisioned(path).sign_in("asha", "wrong", totp(secret)) is None


def test_accounts_file_stays_private_after_a_leftover_temp_file(tmp_path):
    path = tmp_path / "a.json"
    left = path.with_suffix(".tmp")
    left.write_text("")
    left.chmod(0o666)
    Accounts(path).add("asha", PASSWORD)
    if os.name == "posix":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_add_command_writes_where_the_app_looks(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)  # run from some other folder
    used = []
    monkeypatch.setattr(Accounts, "__init__", lambda self, path: used.append(str(path)))
    monkeypatch.setattr(Accounts, "add", lambda self, *a: "A" * 32)
    monkeypatch.setattr("getpass.getpass", lambda *_: PASSWORD)
    monkeypatch.setattr("sys.argv", ["auth", "add", "asha"])
    auth.main()
    assert used == [str(ROOT / "var" / "accounts.json")] and used[0] in capsys.readouterr().out


def test_accounts_made_before_this_change_still_work(tmp_path):
    secret = "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP"
    old = {"asha": {"password": auth.hash_password(PASSWORD), "secret": secret, "role": "lead",
                    "last_step": 0, "fails": 0, "locked_until": 0}}
    (tmp_path / "a.json").write_text(json.dumps(old, indent=1))
    assert Accounts(tmp_path / "a.json").sign_in("asha", PASSWORD, totp(secret)) == "lead"


# ---------------------------------------------------------------------------- decision log
def record(log: AuditLog, note: str = "") -> dict:
    return log.record("asha", "ab" * 32, "hold", "continue", note)


def test_reviewers_recording_together_do_not_look_like_tampering(tmp_path):
    log = AuditLog(tmp_path / "log.jsonl")
    together(8, lambda _: [record(log) for _ in range(4)])
    assert len(log.entries()) == 32 and log.verify() is None


@pytest.mark.parametrize("mark", [" ", "\x85", " ", "\n", "\r"])
def test_a_pasted_note_cannot_break_the_log(tmp_path, mark):
    log = AuditLog(tmp_path / "log.jsonl")
    record(log, f"pasted{mark}₹ text")
    record(log)
    assert log.verify() is None and log.entries()[0]["note"] == f"pasted{mark}₹ text"


def test_a_cut_off_last_line_is_reported_and_recording_goes_on(tmp_path):
    log = AuditLog(tmp_path / "log.jsonl")
    for _ in range(3):
        record(log)
    log.path.write_bytes(log.path.read_bytes()[:-40])  # the computer stopped mid-write
    assert log.verify() == 3 and len(log.entries()) == 2
    assert record(log)["n"] == 4
    assert len(log.entries()) == 3 and log.verify() == 3


@pytest.mark.parametrize("line", ["5", "[]", '{"n": 3}', "not json", "\\xff", "[" * 100_000])
def test_a_line_that_is_not_an_entry_is_reported(tmp_path, line):
    log = AuditLog(tmp_path / "log.jsonl")
    record(log)
    with open(log.path, "a") as fh:
        fh.write(line + "\n")
    assert log.verify() == 2 and len(log.entries()) == 1


def test_logs_written_before_this_change_still_verify(tmp_path):
    log = AuditLog(tmp_path / "log.jsonl")
    record(log, "₹ raised, see p. 2")
    record(log)
    # earlier versions wrote other alphabets and symbols as they are
    log.path.write_text("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in log.entries()),
                        encoding="utf-8")
    assert log.verify() is None and record(log)["n"] == 3 and log.verify() is None


# ---------------------------------------------------------------------------- checkpoint
def checked(tmp_path: Path) -> AuditLog:
    """A new log with its checkpoint started, as the app does with the first decision."""
    log = AuditLog(tmp_path / "log.jsonl", tmp_path / "elsewhere" / "head.json")
    log.initialize_checkpoint()
    return log


def rewrite_checkpoint(audit_log: AuditLog, **changes) -> None:
    saved = json.loads(audit_log.checkpoint_path.read_text(encoding="utf-8"))
    saved.update(changes)
    audit_log.checkpoint_path.write_text(json.dumps(saved), encoding="utf-8")


def test_the_checkpoint_shows_the_newest_entries_were_removed(tmp_path):
    log = checked(tmp_path)
    for _ in range(3):
        record(log)
    log.path.write_bytes(b"".join(line + b"\n" for line in log._lines()[:2]))
    assert log.verify() is None  # the chain alone can't see it
    assert log.verify_checkpoint() is False
    with pytest.raises(LogChanged):
        record(log)
    assert len(log.entries()) == 2


def test_the_checkpoint_shows_a_rebuilt_log(tmp_path):
    log = checked(tmp_path)
    record(log, "first")
    record(log, "second")
    log.path.unlink()
    rebuilt = AuditLog(log.path)  # someone writes a fresh, self-consistent log
    rebuilt.record("asha", "ab" * 32, "hold", "hold", "first")
    rebuilt.record("asha", "ab" * 32, "hold", "hold", "second")
    assert log.verify() is None and log.verify_checkpoint() is False


def test_a_deleted_log_does_not_match_its_checkpoint(tmp_path):
    log = checked(tmp_path)
    record(log)
    log.path.unlink()
    assert log.verify_checkpoint() is False


def test_checkpoint_rejects_middle_entry_modification_and_refuses_to_append(tmp_path):
    log = checked(tmp_path)
    for _ in range(3):
        record(log)
    lines = log._lines()
    middle = json.loads(lines[1])
    middle["note"] = "changed"
    lines[1] = json.dumps(middle).encode()
    log.path.write_bytes(b"\n".join(lines) + b"\n")
    assert log.verify_checkpoint() is False
    with pytest.raises(LogChanged):
        record(log)


@pytest.mark.parametrize("mutation", ["delete", "reorder", "malformed", "previous"])
def test_checkpoint_rejects_invalid_entries_in_covered_prefix(tmp_path, mutation):
    log = checked(tmp_path)
    for _ in range(3):
        record(log)
    lines = log._lines()
    if mutation == "delete":
        del lines[1]
    elif mutation == "reorder":
        lines[0], lines[1] = lines[1], lines[0]
    elif mutation == "malformed":
        lines[1] = b"\xff"
    else:
        middle = json.loads(lines[1])
        middle["previous"] = "f" * 64
        lines[1] = json.dumps(middle).encode()
    log.path.write_bytes(b"\n".join(lines) + b"\n")
    assert log.verify_checkpoint() is False
    with pytest.raises(LogChanged):
        record(log)


@pytest.mark.parametrize("changes", [
    {"entries": 4},
    {"entries": 2},
    {"head": "f" * 64},
    {"log": "elsewhere.jsonl"},
    {"updated_at": "not a timestamp"},
])
def test_checkpoint_rejects_inconsistent_checkpoint_metadata(tmp_path, changes):
    log = checked(tmp_path)
    for _ in range(3):
        record(log)
    rewrite_checkpoint(log, **changes)
    assert log.verify_checkpoint() is False
    with pytest.raises(LogChanged):
        record(log)


def test_a_crash_before_the_checkpoint_is_updated_does_not_stop_recording(tmp_path, monkeypatch):
    log = checked(tmp_path)
    record(log)
    AuditLog(log.path).record("asha", "cd" * 32, "hold", "hold")  # the checkpoint never heard
    assert log.verify_checkpoint() is True and log.checkpoint_entries == 1

    def no_disk(*_):
        raise OSError("disk full")
    monkeypatch.setattr(AuditLog, "_write_checkpoint", no_disk)
    assert record(log)["n"] == 3  # saved, though the checkpoint couldn't be
    monkeypatch.undo()
    assert log.verify_checkpoint() is True and log.checkpoint_entries == 1
    assert record(log)["n"] == 4
    assert log.verify() is None and log.checkpoint_entries == 4


def test_a_line_cut_off_by_a_crash_does_not_stop_recording(tmp_path):
    log = checked(tmp_path)
    record(log)
    record(log)
    with open(log.path, "ab") as fh:
        fh.write(b'{"n": 3, "at": "2026-12')  # the computer stopped mid-write
    assert log.verify_checkpoint() is True
    assert record(log)["n"] == 4
    assert log.verify() == 3 and log.verify_checkpoint() is True


def test_reviewers_recording_together_keep_the_checkpoint(tmp_path):
    log = checked(tmp_path)
    out = together(8, lambda _: [record(log) for _ in range(4)])
    assert not [o for o in out if isinstance(o, Exception)]
    assert len(log.entries()) == 32 and log.verify() is None
    assert log.verify_checkpoint() is True and log.checkpoint_entries == 32
    assert not list(log.checkpoint_path.parent.glob("*.tmp"))


def test_audit_writers_from_separate_processes_keep_the_checkpoint(tmp_path):
    path, checkpoint = tmp_path / "log.jsonl", tmp_path / "head.json"
    log = AuditLog(path, checkpoint)
    log.initialize_checkpoint()
    code = (
        "import sys; from doctrace.security.audit import AuditLog; "
        "log = AuditLog(sys.argv[1], sys.argv[2]); "
        "[log.record('reviewer', 'ab' * 32, 'hold', 'continue') for _ in range(4)]"
    )
    env = {
        **os.environ,
        "PYTHONPATH": f"{ROOT / 'src'}{os.pathsep}{ROOT}",
    }
    processes = [
        subprocess.Popen(
            [sys.executable, "-c", code, str(path), str(checkpoint)],
            cwd=ROOT,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for _ in range(3)
    ]
    for process in processes:
        _, error = process.communicate(timeout=90)
        assert process.returncode == 0, error
    assert len(log.entries()) == 12
    assert log.verify() is None and log.verify_checkpoint() is True


@pytest.mark.parametrize("saved", ["", "not json", "[]", '{"entries": 1}',
                                   '{"entries": "1", "head": "x"}', '{"entries": -1, "head": ""}',
                                   '{"entries": true, "head": ""}'])
def test_a_damaged_checkpoint_stops_recording(tmp_path, saved):
    log = checked(tmp_path)
    record(log)
    log.checkpoint_path.write_text(saved)
    assert log.verify_checkpoint() is False
    with pytest.raises(LogChanged):
        record(log)


def test_starting_a_checkpoint_again_or_on_a_damaged_log_is_refused(tmp_path):
    log = checked(tmp_path)
    with pytest.raises(FileExistsError):
        log.initialize_checkpoint()
    damaged = AuditLog(tmp_path / "other.jsonl", tmp_path / "other-head.json")
    record(damaged)
    damaged.path.write_bytes(damaged.path.read_bytes().replace(b"continue", b"hold"))
    with pytest.raises(RuntimeError):
        damaged.initialize_checkpoint()
    assert not damaged.checkpoint_path.exists()


def test_each_log_has_its_own_checkpoint_outside_the_project(tmp_path, monkeypatch):
    monkeypatch.delenv(FOLDER_SETTING, raising=False)
    root = Path(__file__).resolve().parents[1]
    one, two = checkpoint_for(tmp_path / "a.jsonl"), checkpoint_for(tmp_path / "b.jsonl")
    assert one != two and one.parent == two.parent == checkpoint_folder()
    assert root not in one.parents
    if sys.platform != "win32":
        assert "AppData" not in str(one)  # each system's own place, not a Windows path
    monkeypatch.setenv(FOLDER_SETTING, str(tmp_path / "drive"))
    assert checkpoint_for(tmp_path / "a.jsonl").parent == tmp_path / "drive"


# ---------------------------------------------------------------------------- API
KEY = {"X-API-Key": "k" * 20}


@pytest.fixture
def client(monkeypatch):
    testclient = pytest.importorskip("fastapi.testclient")
    from api.main import app

    monkeypatch.setenv("FRAUDLENS_API_KEY", "k" * 20)
    return testclient.TestClient(app, raise_server_exceptions=False)


def send(client, data: bytes, aa_data: bytes | None = None, headers=KEY, **form):
    files = {"file": ("s.pdf", data)}
    if aa_data is not None:
        files["aa_data"] = ("aa.json", aa_data)
    return client.post("/v1/check", files=files, data=form, headers=headers)


def white_png(side: int) -> bytes:
    """A valid black-and-white picture: tiny as a file, huge once drawn."""
    def chunk(kind: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + kind + body + struct.pack(
            ">I", zlib.crc32(kind + body))

    rows = zlib.compress((b"\0" + b"\xff" * ((side + 7) // 8)) * side, 9)
    head = struct.pack(">IIBBBBB", side, side, 1, 0, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", head) + chunk(b"IDAT", rows)
            + chunk(b"IEND", b""))


def pdf(pages: int = 1, side: float = 600, picture: bytes = b"", **save) -> bytes:
    with pymupdf.open() as doc:
        for _ in range(pages):
            page = doc.new_page(width=side, height=side)
            if picture:
                page.insert_image(page.rect, stream=picture)
        return doc.tobytes(deflate=True, **save)


def test_without_the_key_the_upload_is_never_read(client):
    from api import main

    taken = []

    def body():
        for _ in range(100):
            taken.append(1)
            yield b"x" * 100_000

    async def ask(headers):
        sent, chunks = [], body()

        async def receive():
            return {"type": "http.request", "body": next(chunks, b""), "more_body": True}

        async def send_(message):
            sent.append(message)

        await main.app({"type": "http", "method": "POST", "path": "/v1/check", "raw_path": b"",
                        "root_path": "", "scheme": "http", "query_string": b"", "http_version":
                        "1.1", "headers": headers, "client": None, "server": None}, receive, send_)
        return sent[0]["status"]

    import anyio

    form = (b"content-type", b"multipart/form-data; boundary=b")
    assert anyio.run(ask, [form]) == 401 and taken == []
    assert anyio.run(ask, [form, (b"x-api-key", b"wrong")]) == 401 and taken == []


def test_uploads_stay_in_memory(client, docs, monkeypatch):
    from starlette.datastructures import UploadFile

    on_disk = []
    real = UploadFile.read

    async def read(self, size=-1):
        on_disk.append(self.file._rolled)  # True once a temporary file on disk is in use
        return await real(self, size)

    monkeypatch.setattr(UploadFile, "read", read)
    big = docs["genuine"].read_bytes() + b"\n" * 3_000_000
    assert send(client, big).status_code == 200 and on_disk == [False]


def test_an_oversized_request_is_refused(client):
    r = send(client, b"%PDF" + b"0" * (60 * 1024 * 1024))
    assert r.status_code == 413


@pytest.mark.parametrize("name", ["pages", "page size", "photo", "picture in a page"])
def test_small_files_that_unpack_into_something_huge_are_refused(client, monkeypatch, name):
    from api import main

    monkeypatch.setattr(main, "analyze", lambda *a: pytest.fail("the file was opened and drawn"))
    data = {"pages": lambda: pdf(pages=400), "page size": lambda: pdf(side=14400),
            "photo": lambda: white_png(12_000),
            "picture in a page": lambda: pdf(picture=white_png(12_000))}[name]()
    assert len(data) < 200_000
    r = send(client, data)
    assert r.status_code == 413 and "too" in r.json()["detail"]


def test_locked_and_damaged_files_still_get_an_answer(client):
    locked = pdf(encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="right", owner_pw="o")
    assert send(client, locked).json()["suggested_action"].startswith("Locked")
    assert send(client, locked, password="wrong").json()["suggested_action"].startswith("Locked")
    for junk in (b"hello", b"\xff\xd8\xffjunk", b"%PDF-1.7\n", b"%PDF-1.7\n%%EOF"):
        r = send(client, junk)
        assert r.status_code == 200 and r.json()["type"] == "unreadable"


def test_a_crash_says_nothing_about_the_document(client, docs, monkeypatch, caplog):
    from api import main

    def broken(*_a, **_k):
        raise RuntimeError("SECRET NAME 1,23,456.00")

    monkeypatch.setattr(main, "analyze", broken)
    with caplog.at_level(logging.DEBUG):
        r = send(client, docs["genuine"].read_bytes())
    assert r.status_code == 500 and "SECRET" not in r.text and "SECRET" not in caplog.text
    assert "RuntimeError" in caplog.text  # enough to find the fault


BAD_AA = {
    "empty": b" ", "list": b"[]", "deep": b"[" * 200_000, "not text": b"\xff\xfe\x00",
    "no rows": b'{"Transactions": {"Transaction": []}}',
    **{n: b'{"Transactions": {"Transaction": [{"type": "CREDIT", "amount": %s, '
          b'"currentBalance": %s, "valueDate": "2026-07-01"}]}}' % (a, b)
       for n, a, b in (("infinite", b"1e999", b"1"), ("nan", b"NaN", b"1"),
                       ("infinite balance", b"1", b'"inf"'), ("long number", b"9" * 400, b"1"))}}


@pytest.mark.parametrize("name", BAD_AA)
def test_bad_bank_data_is_a_clear_refusal(client, docs, name):
    with pytest.raises(ValueError, match="Account Aggregator"):
        aa.load(BAD_AA[name])
    r = send(client, docs["genuine"].read_bytes(), BAD_AA[name])
    assert r.status_code == 422 and "Account Aggregator" in r.json()["detail"]


def test_slow_comparisons_run_away_from_the_event_loop(client, docs, monkeypatch):
    from api import main

    where = []
    real = aa.load
    monkeypatch.setattr(main.aa, "load", lambda s: where.append(threading.current_thread().name)
                        or real(s))
    good = json.dumps(aa.dump(parse_statement(parse_pdf(docs["genuine"])))).encode()
    assert send(client, docs["genuine"].read_bytes(), good).json()["bank_check"] == "matches"
    assert "worker" in where[0].lower()


def test_the_api_stops_the_ocr_runtime_reporting_home():
    """ONNX Runtime sends usage reports over the internet unless this is set before it loads."""
    env = {k: v for k, v in os.environ.items() if k != "ORT_DISABLE_TELEMETRY"}
    code = "import api.main, os, sys; assert 'onnxruntime' not in sys.modules; " \
           "print(os.environ['ORT_DISABLE_TELEMETRY'])"
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True,
                         env={**env, "PYTHONPATH": f"{ROOT / 'src'}{os.pathsep}{ROOT}"})
    assert out.stdout.strip() == "1", out.stderr


# ---------------------------------------------------------------------------- the bank's own record
@pytest.fixture(scope="module")
def honest(docs):
    """A genuine statement's report, and the bank's reply for it as JSON-like data."""
    rep = analyze(docs["genuine"], docs["model"])
    return rep, aa.dump(rep.statement)


def reply(raw: dict, change=lambda rows: rows, **period) -> list[aa.AATxn]:
    raw = copy.deepcopy(raw)
    box = raw["Account"]["Transactions"]
    box["Transaction"] = change(box["Transaction"])
    box.update(period)
    return aa.load(json.dumps(raw))


def forge(rep, change):
    """The same report after `change` has edited its rows, as if the file said so."""
    st = copy.deepcopy(rep.statement)
    change(st)
    return replace(rep, statement=st)


def kinds(rep) -> set[str]:
    return {f.check_id for f in rep.findings if f.layer == "bank"}


def swap_a_day(rows: list[dict]) -> list[dict]:
    """The bank lists two transactions of one day the other way round, with its own balances."""
    i = next(i for i in range(1, len(rows) - 1) if rows[i]["valueDate"] == rows[i + 1]["valueDate"]
             and rows[i]["amount"] != rows[i + 1]["amount"])
    rows = copy.deepcopy(rows)
    balance = float(rows[i - 1]["currentBalance"])
    rows[i], rows[i + 1] = rows[i + 1], rows[i]
    for r in rows[i : i + 2]:
        balance += float(r["amount"]) * (1 if r["type"] == "CREDIT" else -1)
        r["currentBalance"] = f"{balance:.2f}"
    return rows


@pytest.mark.parametrize("name,change", {
    "newest first": lambda rows: rows[::-1],
    "a day in another order": swap_a_day,
    "every row sent twice": lambda rows: [r for r in rows for _ in range(2)],
    "no balances": lambda rows: [{**r, "currentBalance": ""} for r in rows],
    "no descriptions": lambda rows: [{**r, "narration": None} for r in rows],
    "other punctuation": lambda rows: [{**r, "narration": r["narration"].lower().replace(
        "/", " - ")} for r in rows],
    "later rows too": lambda rows: [*rows, {**rows[-1], "valueDate": "2027-01-05", "txnId": "z"}],
}.items())
def test_an_honest_statement_matches_however_the_bank_lists_it(honest, name, change):
    rep, raw = honest
    got = aa.verify(rep, reply(raw, change))
    assert (got.bank_check, got.action, kinds(got)) == ("matches", "continue", set()), name


def test_bank_data_for_part_of_the_period_never_accuses_or_clears(honest):
    rep, raw = honest
    cut = sorted(r["valueDate"] for r in raw["Account"]["Transactions"]["Transaction"])[20]
    later = reply(raw, lambda rows: [r for r in rows if r["valueDate"] >= cut], startDate=cut)
    got = aa.verify(rep, later)
    assert (got.bank_check, got.action, kinds(got)) == ("partly covered", "aa_step_up", set())

    def raise_last(st):
        st.txns[-1].debit, st.txns[-1].credit = None, 99_999.0

    assert aa.verify(forge(rep, raise_last), later).action == "hold"


def test_descriptions_the_bank_writes_its_own_way_are_not_an_accusation(honest):
    rep, raw = honest
    short = reply(raw, lambda rows: [{**r, "narration": r["narration"][:12]} for r in rows])
    got = aa.verify(rep, short)
    assert got.bank_check == "rows match" and got.action == rep.action == "continue"


def raise_one_balance(st):
    st.txns[10].balance += 500_000


def raise_all_balances(st):
    for t in st.txns:
        t.balance += 500_000


def add_a_salary(st):
    last = st.txns[-1]
    month_end = last.date.replace(day=28) if last.date.day < 28 else last.date
    st.txns.append(replace(last, date=month_end, debit=None, credit=90_000.0,
                           balance=last.balance + 90_000))


def drop_the_end(st):
    first, last = st.txns[0].date, st.txns[-1].date
    st.period = (first.replace(day=1), last)
    del st.txns[-6:]


def one_paisa(st):
    t = next(t for t in st.txns if t.credit)
    t.credit += 0.01


@pytest.mark.parametrize("change,kind", [
    (raise_one_balance, "bank.balance_differs"), (raise_all_balances, "bank.balance_differs"),
    (add_a_salary, "bank.row_unknown"), (drop_the_end, "bank.row_missing"),
    (one_paisa, "bank.amount_differs")])
def test_any_changed_number_is_held(honest, change, kind):
    rep, raw = honest
    got = aa.verify(forge(rep, change), reply(raw))
    assert (got.bank_check, got.action) == ("differs", "hold") and kind in kinds(got)


def test_a_description_turned_into_a_salary_is_not_cleared(honest):
    rep, raw = honest
    for text in ("NEFT/{}/BIG EMPLOYER LTD/SALARY", "{}/SALARY"):
        def rename(st, text=text):
            t = next(t for t in st.txns if "SALAR" not in t.narration)
            t.narration = text.format(t.narration)

        got = aa.verify(forge(rep, rename), reply(raw))
        assert (got.bank_check, got.action) == ("differs", "manual_review")
        assert kinds(got) == {"bank.narration_differs"} and "SALARY" in got.findings[0].message


def test_matching_rows_do_not_clear_an_edited_name(honest, docs, tmp_path):
    """The rows are right, but the account holder was painted over: that evidence must stand."""
    _, raw = honest
    with pymupdf.open(docs["genuine"]) as doc:
        page = doc[0]
        box = page.search_for("Account Holder")[0]
        line = pymupdf.Rect(box.x0, box.y0, 400, box.y1)
        page.draw_rect(line, color=None, fill=(1, 1, 1))
        page.insert_text((box.x0, box.y1 - 2), "Account Holder : SOMEONE ELSE", fontsize=7.7)
        doc.save(tmp_path / "name.pdf", encryption=pymupdf.PDF_ENCRYPT_NONE)
    rep = analyze(tmp_path / "name.pdf", docs["model"])
    got = aa.verify(rep, reply(raw))
    assert "integrity.hidden_text" in {f.check_id for f in rep.findings}
    assert got.bank_check == "rows match" and got.action in ("manual_review", "hold")


def test_wrapper_doubts_are_still_settled_by_a_match(honest):
    rep, raw = honest
    doubt = [Finding("provenance.producer", "provenance", 0.9, "another program")]
    got = aa.verify(replace(rep, findings=doubt, action="aa_step_up"), reply(raw))
    assert (got.bank_check, got.action) == ("matches", "continue")


def test_data_for_another_account_does_not_clear_the_document(honest):
    rep, raw = honest
    other = reply(raw, lambda rows: [{**r, "amount": f"{float(r['amount']) + 7:.2f}"}
                                     for r in rows])
    got = aa.verify(rep, other)
    assert (got.bank_check, got.action, kinds(got)) == ("other account", "aa_step_up", set())


def test_a_large_reply_is_compared_quickly(honest):
    rep, raw = honest
    many = reply(raw, lambda rows: rows + [{**rows[i % len(rows)], "txnId": f"X{i}"}
                                           for i in range(50_000)])
    t0 = time.perf_counter()
    assert aa.verify(rep, many).bank_check == "differs"
    assert time.perf_counter() - t0 < 10


@needs_ocr
def test_scans_are_compared_without_blaming_the_reader(docs, honest, tmp_path):
    """A clean scan is cleared or left as it was; a number pasted on one is held."""
    _, raw = honest
    folder = tmp_path / "knb"
    folder.mkdir()
    (folder / "s.pdf").write_bytes(docs["genuine"].read_bytes())
    to_scan(folder / "s.pdf", tmp_path / "clean.pdf", 1)
    clean = aa.verify(analyze(tmp_path / "clean.pdf", docs["model"]), reply(raw))
    assert clean.bank_check in ("matches", "partly read") and kinds(clean) == set()
    patch_scan(folder / "s.pdf", tmp_path / "pasted.pdf", 5, careful=True)
    pasted = aa.verify(analyze(tmp_path / "pasted.pdf", docs["model"]), reply(raw))
    assert (pasted.bank_check, pasted.action) == ("differs", "hold")


def retype_balance(src: Path, dst: Path, t, kit) -> None:
    """Cover or remove one printed balance and type a larger one, leaving all else alone."""
    dst.write_bytes(src.read_bytes())
    doc = pymupdf.open(dst)
    page = doc[t.page]
    span = next(s for s in tamper._spans(page) if s["text"].strip() == t.balance_text
                and abs(s["bbox"][1] - t.balance_bbox[1]) < 2)
    tamper._retype(page, span, tamper._fmt(t.balance + 250_000, "indian"), kit,
                   "overlay" if kit.kind == "overlay" else "redact")
    if kit.kind == "overlay":
        doc.save(dst, incremental=True, encryption=pymupdf.PDF_ENCRYPT_KEEP)
    else:
        dst.write_bytes(doc.tobytes(garbage=3, deflate=True))
    doc.close()


def blank_balances(where):
    return lambda rows: [{**r, "currentBalance": ""} if where(i) else r
                         for i, r in enumerate(rows)]


@pytest.mark.parametrize("kit", ["quickedit", "clearedit", "silentfix"])
def test_a_retyped_balance_is_never_cleared(honest, docs, tmp_path, kit):
    """Only one running balance is changed; every amount and the last balance stay right."""
    rep, raw = honest
    t = rep.statement.txns[len(rep.statement.txns) // 2]
    retype_balance(docs["genuine"], tmp_path / "b.pdf", t, tamper.KITS[kit])
    edited = analyze(tmp_path / "b.pdf", docs["model"])
    assert edited.action != "continue"
    # the bank's reply has every balance, lacks the one that was changed, or has none at all
    for gap in (lambda i: False, lambda i: i == t.index - 1, lambda i: True):
        got = aa.verify(edited, reply(raw, blank_balances(gap)))
        assert got.bank_check not in ("matches", "") and got.action in ("manual_review", "hold")


def test_balances_raised_from_a_row_the_bank_left_blank_are_held(honest):
    rep, raw = honest

    def raise_from_the_tenth(st):
        for t in st.txns[10:]:
            t.balance += 250_000

    got = aa.verify(forge(rep, raise_from_the_tenth), reply(raw, blank_balances(lambda i: i == 10)))
    assert (got.bank_check, got.action) == ("differs", "hold")


@pytest.mark.parametrize("in_document,in_reply", [(3, 1), (1, 3), (3, 4)])
def test_missing_balances_alone_never_accuse(honest, in_document, in_reply):
    """Some balances unreadable in the document, some not sent by the bank: still a match."""
    rep, raw = honest

    def lose_some(st):
        for t in st.txns[::in_document] if in_document > 1 else []:
            t.balance = None

    sent = blank_balances(lambda i: in_reply > 1 and i % in_reply == 0)
    got = aa.verify(forge(rep, lose_some), reply(raw, sent))
    assert (got.bank_check, got.action, kinds(got)) == ("matches", "continue", set())


def test_the_page_footer_is_not_a_changed_description(honest):
    rep, raw = honest
    # the parser keeps footers out of descriptions; one that still gets in changes nothing
    assert not any(" Page 1 of" in t.narration for t in rep.statement.txns)

    def footer(st):
        last = [t for t in st.txns if t.page == 0][-1]
        last.narration += " Page 1 of 3"

    assert aa.verify(forge(rep, footer), reply(raw)).bank_check == "matches"


@pytest.mark.parametrize("check,place,answer", [
    ("hidden_text", "amount", True), ("hidden_text", "balance", True),
    ("hidden_text", "header", False), ("revision_change", "header", False),
    ("font_mismatch", "amount", True), ("late_text", "amount", True),
    ("running_balance", "balance", True), ("running_balance", "opening", False),
    ("closing_balance", None, False), ("font_copies", None, False),
    ("scan_patch", "balance", True), ("reference_date", "row", True)])
def test_a_match_clears_only_what_the_bank_answers(honest, check, place, answer):
    """The bank's rows speak for the amounts, balances and descriptions in them, not for a name
    above the table or an opening balance."""
    rep, raw = honest
    t = rep.statement.txns[0 if place == "opening" else 12]
    box = {"amount": t.amount_bbox, "balance": t.balance_bbox, "opening": t.balance_bbox,
           "row": t.row_bbox, "header": (36, 80, 200, 90), None: None}[place]
    f = Finding(f"integrity.{check}", "integrity", 0.95, "", t.page if box else None, box)
    got = aa.verify(replace(rep, findings=[f], action="hold"), reply(raw))
    assert got.bank_check == ("matches" if answer else "rows match")
    assert (got.action == "continue") == answer


def test_a_misread_balance_on_a_scan_is_not_an_accusation(honest):
    """OCR got one balance wrong. Without a sum that stayed broken, that's the reader's doubt."""
    rep, raw = honest
    scan = replace(forge(rep, raise_one_balance), parsed=replace(rep.parsed, ocr=True),
                   action="aa_step_up", findings=[])
    got = aa.verify(scan, reply(raw))
    assert (got.bank_check, got.action, kinds(got)) == ("partly read", "aa_step_up", set())
    t = scan.statement.txns[10]
    broken = Finding("integrity.running_balance", "integrity", 0.9, "", t.page, t.balance_bbox,
                     {"line": t.line})  # still broken after reading it again at several zooms
    assert aa.verify(replace(scan, findings=[broken]), reply(raw)).bank_check == "differs"


def test_any_mix_of_changed_balances_is_never_a_match(honest):
    """Amounts stay right and the bank may leave balances out: 200 seeded random edits."""
    rep, raw = honest
    rng = random.Random(7)
    n = len(rep.statement.txns)
    for _ in range(200):
        blank = set(rng.sample(range(n), rng.randint(0, n // 2)))
        sent = reply(raw, blank_balances(blank.__contains__))
        edited = rng.sample([i for i in range(n) if i not in blank], rng.randint(1, 5))
        shift = rng.choice([-5_000, 0.5, 40_000])

        def change(st, rows=edited, by=shift):
            for i in rows:
                st.txns[i].balance += by

        got = aa.verify(forge(rep, change), sent)
        assert (got.bank_check, got.action) == ("differs", "hold"), (edited, sorted(blank))
        assert aa.verify(rep, sent).bank_check == "matches", sorted(blank)


def test_comparing_never_changes_what_it_was_given(honest):
    """The app keeps one copy of the bank's reply and compares it again and again."""
    rep, raw = honest
    bank = reply(raw)
    doc = forge(rep, raise_one_balance)
    before = copy.deepcopy((doc.statement, doc.findings, doc.action, doc.score, list(bank)))
    results = [aa.verify(doc, bank) for _ in range(3)]
    assert [(r.bank_check, r.action, r.findings) for r in results[1:]] == [
        (results[0].bank_check, results[0].action, results[0].findings)] * 2
    assert (doc.statement, doc.findings, doc.action, doc.score, list(bank)) == before
    for kept in (copy.deepcopy(bank), pickle.loads(pickle.dumps(bank))):  # how a cache stores it
        assert kept == bank and (kept.start, kept.end) == (bank.start, bank.end) != (None, None)
