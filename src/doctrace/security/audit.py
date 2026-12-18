"""A decision log that shows if anyone changed it, with an optional checkpoint kept elsewhere.

Each line holds a hash of itself and of the line before, so changing, removing or moving an
entry shows, as long as a later entry is still there. Entries hold the file's fingerprint
(SHA-256), the reviewer, the decision and the reason the reviewer typed. Nothing is copied from
the document, but the reason is free text, so the app asks reviewers to leave out names and
account numbers.

Limits: the log can't show on its own that the newest entries were removed, or that someone who
can write to the file rebuilt all of it. The checkpoint (the latest hash and the number of
entries, kept in another file) helps detect both. It is not protection against an attacker who
can modify both files.
"""

from __future__ import annotations

import hashlib
import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from doctrace.security.lock import only_writer

GENESIS = "0" * 64
FIELDS = {"n", "at", "user", "file_sha256", "suggested", "decision", "note", "previous", "hash"}


def _digest(entry: dict[str, Any]) -> str:
    body = {k: v for k, v in entry.items() if k != "hash"}
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False)
                          .encode("utf-8", "surrogatepass")).hexdigest()


def _parse(line: bytes) -> dict[str, Any] | None:
    """The entry on one line, or None if it was cut off or isn't an entry."""
    try:
        entry = json.loads(line)
    except (ValueError, RecursionError):
        return None
    return entry if isinstance(entry, dict) and entry.keys() >= FIELDS else None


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
        with only_writer(self.path):
            checkpoint_status = self.verify_checkpoint()
            if checkpoint_status is False:
                raise RuntimeError("Audit checkpoint mismatch; refusing to append.")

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

            if checkpoint_status is True:
                self._write_checkpoint()
        return entry

    def verify(self) -> int | None:
        """None if every entry fits the one before it, else the number of the first that doesn't.

        Entries removed from the end don't show here: see the limits above.
        """
        previous = GENESIS
        for i, e in enumerate(map(_parse, self._lines()), 1):
            if e is None or e["n"] != i or e["previous"] != previous or e["hash"] != _digest(e):
                return i
            previous = e["hash"]
        return None

    def verify_checkpoint(self) -> bool | None:
        """True if matched, False if mismatched, None if absent or unconfigured."""
        if self.checkpoint_path is None or not self.checkpoint_path.exists():
            return None

        try:
            if self.verify() is not None:
                return False

            saved = json.loads(
                self.checkpoint_path.read_text(encoding="utf-8")
            )
            return (
                saved.get("head") == self.head
                and saved.get("entries") == len(self.entries())
            )
        except (OSError, ValueError, TypeError):
            return False

    def initialize_checkpoint(self) -> None:
        """Explicitly trust the current intact log as the initial checkpoint."""
        if self.checkpoint_path is None:
            raise RuntimeError("No checkpoint path has been configured.")
        if self.checkpoint_path.exists():
            raise FileExistsError("Checkpoint already exists; refusing to overwrite it.")
        if self.verify() is not None:
            raise RuntimeError("Cannot checkpoint a damaged audit log.")

        self._write_checkpoint()

    def _write_checkpoint(self) -> None:
        assert self.checkpoint_path is not None
        self.checkpoint_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "head": self.head,
            "entries": len(self.entries()),
            "updated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        }
        temporary = self.checkpoint_path.with_suffix(
            self.checkpoint_path.suffix + ".tmp"
        )
        fd = os.open(
            temporary,
            os.O_WRONLY | os.O_CREAT | os.O_TRUNC,
            0o600,
        )
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            json.dump(payload, file, ensure_ascii=False)
            file.write("\n")
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, self.checkpoint_path)
