
"""A hash-chained decision log with an optional external checkpoint.

The checkpoint helps detect replacement or rollback of the complete log.
It is not protection against an attacker who can modify both files.
"""

from __future__ import annotations

import hashlib
import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

GENESIS = "0" * 64


def _digest(entry: dict[str, Any]) -> str:
    body = {k: v for k, v in entry.items() if k != "hash"}
    encoded = json.dumps(body, sort_keys=True, ensure_ascii=False).encode()
    return hashlib.sha256(encoded).hexdigest()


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

    def entries(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        return [
            json.loads(line)
            for line in self.path.read_text(encoding="utf-8").splitlines()
            if line
        ]

    @property
    def head(self) -> str:
        rows = self.entries()
        return rows[-1]["hash"] if rows else GENESIS

    def verify(self) -> int | None:
        """Return the first broken entry number, or None if intact."""
        previous = GENESIS
        for i, entry in enumerate(self.entries(), 1):
            if (
                entry.get("n") != i
                or entry.get("previous") != previous
                or entry.get("hash") != _digest(entry)
            ):
                return i
            previous = entry["hash"]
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

    def record(
        self,
        user: str,
        file_sha256: str,
        suggested: str,
        decision: str,
        note: str = "",
    ) -> dict[str, Any]:
        if self.verify() is not None:
            raise RuntimeError("Cannot append to a damaged audit log.")

        checkpoint_status = self.verify_checkpoint()
        if checkpoint_status is False:
            raise RuntimeError("Audit checkpoint mismatch; refusing to append.")

        rows = self.entries()
        entry = {
            "n": len(rows) + 1,
            "at": datetime.now(UTC).isoformat(timespec="seconds"),
            "user": user,
            "file_sha256": file_sha256,
            "suggested": suggested,
            "decision": decision,
            "note": note,
            "previous": rows[-1]["hash"] if rows else GENESIS,
        }
        entry["hash"] = _digest(entry)

        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(
            self.path,
            os.O_WRONLY | os.O_CREAT | os.O_APPEND,
            0o600,
        )
        with os.fdopen(fd, "a", encoding="utf-8") as file:
            file.write(json.dumps(entry, ensure_ascii=False) + "\n")
            file.flush()
            os.fsync(file.fileno())

        if checkpoint_status is True:
            self._write_checkpoint()

        return entry
