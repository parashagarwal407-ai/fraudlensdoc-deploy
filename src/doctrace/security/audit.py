"""A decision log that shows if anyone changed it, with a checkpoint kept somewhere else.

Each line holds a hash of itself and of the line before, so changing, removing or moving an
entry shows, as long as a later entry is still there. Entries hold the file's fingerprint
(SHA-256), the reviewer, the decision and the reason the reviewer typed. Nothing is copied from
the document, but the reason is free text, so the app asks reviewers to leave out names and
account numbers.

The log can't show on its own that the newest entries were removed, or that someone who can
write to the file rebuilt all of it. The checkpoint, a second file outside the project folder,
holds the number of entries and the latest hash, so both show. It is not protection against
someone who can change both files, and neither file proves who made an entry.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from doctrace.security.lock import only_writer

GENESIS = "0" * 64
FIELDS = {"n", "at", "user", "file_sha256", "suggested", "decision", "note", "previous", "hash"}
FOLDER_SETTING = "FRAUDLENSDOC_CHECKPOINTS"  # set it to keep checkpoints on another drive


class LogChanged(RuntimeError):
    """Entries the checkpoint covers were removed or changed, so nothing more is recorded."""


def checkpoint_folder() -> Path:
    """FRAUDLENSDOC_CHECKPOINTS if set, else this computer's usual folder for app data."""
    if folder := os.environ.get(FOLDER_SETTING):
        return Path(folder)
    home = Path.home()
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or home / "AppData" / "Local")
    elif sys.platform == "darwin":
        base = home / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_STATE_HOME") or home / ".local" / "state")
    return base / "FraudLensDoc"


def checkpoint_for(log: str | Path) -> Path:
    """Each log gets its own checkpoint, so two copies of the project on one computer don't
    look like tampering to each other."""
    where = hashlib.sha256(str(Path(log).resolve()).encode()).hexdigest()[:12]
    return checkpoint_folder() / f"audit-head-{where}.json"


def _digest(entry: dict[str, Any]) -> str:
    body = {k: v for k, v in entry.items() if k != "hash"}
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False)
                          .encode("utf-8", "surrogatepass")).hexdigest()


def _parse(line: bytes) -> dict[str, Any] | None:
    """The entry on one line, or None if it was cut off or isn't an entry."""
    try:
        entry = json.loads(line)
    except (UnicodeError, ValueError, RecursionError):
        return None
    return entry if isinstance(entry, dict) and entry.keys() >= FIELDS else None


def _valid_entry(entry: dict[str, Any] | None, number: int, previous: str) -> bool:
    """Whether an entry has the expected types, sequence number, link and digest."""
    if entry is None:
        return False
    if type(entry.get("n")) is not int or entry["n"] != number:
        return False
    if any(not isinstance(entry.get(key), str) for key in
           ("at", "user", "file_sha256", "suggested", "decision", "note", "previous", "hash")):
        return False
    try:
        return entry["previous"] == previous and entry["hash"] == _digest(entry)
    except (TypeError, ValueError, RecursionError):
        return False


class AuditLog:
    def __init__(
        self,
        path: str | Path,
        checkpoint_path: str | Path | None = None,
    ):
        self.path = Path(path)
        self.checkpoint_path = (
            Path(checkpoint_path) if checkpoint_path is not None else None
        )

    def _lines(self) -> list[bytes]:
        """One entry per newline. A pasted note can hold other characters that Python would
        also treat as line ends, so splitlines() isn't safe here."""
        if not self.path.exists():
            return []
        return [line for line in self.path.read_bytes().split(b"\n") if line.strip()]

    def entries(self) -> list[dict[str, Any]]:
        """Every entry that can be read; `verify` reports the ones that can't."""
        return [e for e in map(_parse, self._lines()) if e is not None]

    @property
    def head(self) -> str:
        rows = self.entries()
        return rows[-1]["hash"] if rows else GENESIS

    def record(self, user: str, file_sha256: str, suggested: str, decision: str, note: str = ""
               ) -> dict[str, Any]:
        """Add a decision. Raises LogChanged, and adds nothing, if the log no longer matches
        its checkpoint. A cut-off line from a crash doesn't stop recording: `verify` reports
        it."""
        with only_writer(self.path):
            checkpoint_status = self.verify_checkpoint()
            if checkpoint_status is False:
                raise LogChanged("The decision log no longer matches its checkpoint.")

            old = self.path.read_bytes() if self.path.exists() else b""
            entry = {"n": len(self._lines()) + 1,
                     "at": datetime.now(UTC).isoformat(timespec="seconds"),
                     "user": user, "file_sha256": file_sha256, "suggested": suggested,
                     "decision": decision, "note": note, "previous": self.head}
            entry["hash"] = _digest(entry)
            fresh = b"\n" if old and not old.endswith(b"\n") else b""  # after a cut-off line
            fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            with os.fdopen(fd, "ab") as fh:
                fh.write(fresh + json.dumps(entry).encode() + b"\n")
                fh.flush()
                os.fsync(fh.fileno())

            if checkpoint_status is True and self.verify() is None:
                # if this fails, the decision is still saved and the page shows the checkpoint
                # is behind; the next decision brings it up to date
                with contextlib.suppress(OSError):
                    self._write_checkpoint(entry["n"], entry["hash"])
        return entry

    def verify(self) -> int | None:
        """None if every entry fits the one before it, else the number of the first that doesn't.

        Entries removed from the end don't show here: `verify_checkpoint` covers that.
        """
        previous = GENESIS
        for i, e in enumerate(map(_parse, self._lines()), 1):
            if e is None or not _valid_entry(e, i, previous):
                return i
            previous = e["hash"]
        return None

    def _saved(self) -> tuple[int, str] | None:
        """(entries, head) from the checkpoint, or None if there isn't one or it can't be read."""
        if self.checkpoint_path is None:
            raise RuntimeError("No checkpoint path has been configured.")
        try:
            saved = json.loads(self.checkpoint_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, ValueError, TypeError, RecursionError):
            return None
        if not isinstance(saved, dict):
            return None
        n, head = saved.get("entries"), saved.get("head")
        log_path, updated_at = saved.get("log"), saved.get("updated_at")
        if not isinstance(n, int) or isinstance(n, bool) or n < 0:
            return None
        if (not isinstance(head, str) or len(head) != 64
                or any(ch not in "0123456789abcdef" for ch in head)):
            return None
        try:
            if not isinstance(log_path, str) or Path(log_path).resolve() != self.path.resolve():
                return None
            stamp = datetime.fromisoformat(updated_at)
        except (OSError, RuntimeError, TypeError, ValueError):
            return None
        if stamp.tzinfo is None or stamp.utcoffset() is None:
            return None
        return n, head

    @property
    def checkpoint_entries(self) -> int | None:
        """How many entries the checkpoint covers, if it can be read."""
        if self.checkpoint_path is None or not self.checkpoint_path.exists():
            return None
        saved = self._saved()
        return saved[0] if saved else None

    def verify_checkpoint(self) -> bool | None:
        """True if every entry the checkpoint covers is still there, unchanged; False if any
        was removed or changed, or the checkpoint can't be read; None if there's no checkpoint.

        Entries added after the checkpoint was saved don't count against it: after a crash
        between saving a decision and updating the checkpoint, recording goes on.
        """
        if self.checkpoint_path is None or not self.checkpoint_path.exists():
            return None
        saved = self._saved()
        if saved is None:
            return False
        n, head = saved
        lines = self._lines()
        if len(lines) < n:
            return False
        if n == 0:
            return head == GENESIS
        previous = GENESIS
        for number, line in enumerate(lines[:n], 1):
            entry = _parse(line)
            if not _valid_entry(entry, number, previous):
                return False
            previous = entry["hash"]  # validated as a string by _valid_entry
        return previous == head

    def initialize_checkpoint(self) -> None:
        """Explicitly trust the current intact log as the initial checkpoint."""
        if self.checkpoint_path is None:
            raise RuntimeError("No checkpoint path has been configured.")
        with only_writer(self.path):
            if self.checkpoint_path.exists():
                raise FileExistsError("Checkpoint already exists; refusing to overwrite it.")
            if self.verify() is not None:
                raise RuntimeError("Cannot checkpoint a damaged audit log.")
            self._write_checkpoint(len(self._lines()), self.head)

    def _write_checkpoint(self, entries: int, head: str) -> None:
        """Write a new file and swap it in, so the checkpoint is never half written."""
        if self.checkpoint_path is None:
            raise RuntimeError("No checkpoint path has been configured.")
        self.checkpoint_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "log": str(self.path.resolve()),
            "entries": entries,
            "head": head,
            "updated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        }
        fd, temporary = tempfile.mkstemp(dir=self.checkpoint_path.parent,
                                         prefix=self.checkpoint_path.name, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as file:
                json.dump(payload, file, ensure_ascii=False)
                file.write("\n")
                file.flush()
                os.fsync(file.fileno())
            os.replace(temporary, self.checkpoint_path)
        except BaseException:
            Path(temporary).unlink(missing_ok=True)
            raise
