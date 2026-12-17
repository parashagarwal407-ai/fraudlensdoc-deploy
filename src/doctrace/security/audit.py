"""A decision log that shows if anyone changed it.

Each line holds a hash of itself and of the line before, so editing, deleting or reordering an
old entry breaks every hash after it. Entries hold the file's fingerprint (SHA-256) and the
decision, never names, account numbers or amounts from the document.

Limit: someone who can rewrite the whole file can rebuild the chain. Writing down the latest
hash somewhere else (`head`) closes that gap.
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
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False).encode()
                          ).hexdigest()


class AuditLog:
    def __init__(self, path: str | Path):
        self.path = Path(path)

    def entries(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        return [json.loads(line) for line in self.path.read_text().splitlines() if line]

    @property
    def head(self) -> str:
        rows = self.entries()
        return rows[-1]["hash"] if rows else GENESIS

    def record(self, user: str, file_sha256: str, suggested: str, decision: str, note: str = ""
               ) -> dict[str, Any]:
        rows = self.entries()
        entry = {"n": len(rows) + 1, "at": datetime.now(UTC).isoformat(timespec="seconds"),
                 "user": user, "file_sha256": file_sha256, "suggested": suggested,
                 "decision": decision, "note": note,
                 "previous": rows[-1]["hash"] if rows else GENESIS}
        entry["hash"] = _digest(entry)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
        return entry

    def verify(self) -> int | None:
        """None if the log is intact, else the number of the first entry that doesn't fit."""
        previous = GENESIS
        for i, e in enumerate(self.entries(), 1):
            if e.get("n") != i or e.get("previous") != previous or e.get("hash") != _digest(e):
                return i
            previous = e["hash"]
        return None
