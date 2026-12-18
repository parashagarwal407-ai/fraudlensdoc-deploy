"""Reviewer accounts: scrypt password hashes and time-based one-time codes (RFC 6238).

    python -m doctrace.security.auth add asha --role reviewer

Standard library only. Accounts live in one local file that only its owner can read. Roles:
a reviewer can record decisions; a lead can also read the whole decision log.
"""

from __future__ import annotations

import argparse
import base64
import getpass
import hashlib
import hmac
import json
import math
import os
import secrets
import struct
import tempfile
import time
from pathlib import Path
from urllib.parse import quote

from doctrace.security.lock import only_writer

# The file the app reads, wherever the command is run from.
FILE = Path(__file__).resolve().parents[3] / "var" / "accounts.json"
ROLES = ("reviewer", "lead")
STEP = 30  # seconds per code
MAX_TRIES, LOCK_SECONDS = 5, 300
MIN_PASSWORD = 10
NOBODY = "00" * 16 + "$"  # a stored password that nothing matches
_SCRYPT = {"n": 2**14, "r": 8, "p": 1, "dklen": 32}


def hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, **_SCRYPT)
    return f"{salt.hex()}${digest.hex()}"


def check_password(password: str, stored: str) -> bool:
    salt, _, _ = stored.partition("$")
    return hmac.compare_digest(hash_password(password, bytes.fromhex(salt)), stored)


def new_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode()


def totp(secret: str, at: float | None = None, digits: int = 6) -> str:
    counter = int((time.time() if at is None else at) // STEP)
    mac = hmac.new(base64.b32decode(secret), struct.pack(">Q", counter), hashlib.sha1).digest()
    cut = mac[-1] & 0x0F
    number = struct.unpack(">I", mac[cut : cut + 4])[0] & 0x7FFFFFFF
    return str(number % 10**digits).zfill(digits)


def enrol_uri(user: str, secret: str) -> str:
    """What an authenticator app reads from the QR code."""
    return f"otpauth://totp/FraudLensDoc:{quote(user)}?secret={secret}&issuer=FraudLensDoc"


class Accounts:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.users: dict[str, dict] = {}
        self._load()

    def _load(self) -> None:
        if not self.path.exists():
            self.users = {}
            return
        try:
            loaded = json.loads(self.path.read_text(encoding="utf-8"))
        except (UnicodeError, ValueError, RecursionError) as exc:
            raise ValueError("reviewer account file is malformed") from exc
        if not isinstance(loaded, dict) or any(
            not self._valid_account(user, account) for user, account in loaded.items()
        ):
            raise ValueError("reviewer account file has an invalid structure")
        self.users = loaded

    @staticmethod
    def _valid_account(user: object, account: object) -> bool:
        if (not isinstance(user, str) or not user or user != user.strip()
                or not isinstance(account, dict)):
            return False
        required = {"password", "secret", "role", "last_step", "fails", "locked_until"}
        if not required.issubset(account):
            return False
        stored, secret, role = account["password"], account["secret"], account["role"]
        if (not isinstance(stored, str) or len(stored) != 97
                or not isinstance(secret, str) or len(secret) != 32 or role not in ROLES):
            return False
        salt, separator, digest = stored.partition("$")
        try:
            valid_password = (separator == "$" and len(bytes.fromhex(salt)) == 16
                              and len(bytes.fromhex(digest)) == _SCRYPT["dklen"])
            valid_secret = len(base64.b32decode(secret, casefold=False)) == 20
        except (ValueError, TypeError):
            return False
        last_step, fails, locked_until = (account["last_step"], account["fails"],
                                         account["locked_until"])
        if (not isinstance(locked_until, (int, float)) or isinstance(locked_until, bool)):
            return False
        try:
            finite_lock = math.isfinite(locked_until)
        except OverflowError:
            return False
        valid_counters = (
            isinstance(last_step, int) and not isinstance(last_step, bool) and last_step >= 0
            and isinstance(fails, int) and not isinstance(fails, bool)
            and 0 <= fails < MAX_TRIES
            and finite_lock and locked_until >= 0
        )
        return valid_password and valid_secret and valid_counters

    @classmethod
    def require_provisioned(cls, path: str | Path) -> Accounts:
        """Load a valid account store required for reviewer access."""
        file = Path(path)
        if not file.is_file():
            raise FileNotFoundError("reviewer accounts are not provisioned")
        accounts = cls(file)
        if not accounts.users:
            raise ValueError("no reviewer accounts are provisioned")
        return accounts

    def _save(self) -> None:
        """Write a private temporary file, then swap it in, so the file is never half-written."""
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=self.path.name, suffix=".tmp")
        with os.fdopen(fd, "w") as fh:
            json.dump(self.users, fh, indent=1)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, self.path)

    def add(self, user: str, password: str, role: str = "reviewer") -> str:
        """Create an account; returns the authenticator secret, shown once."""
        if role not in ROLES:
            raise ValueError(f"role must be one of {', '.join(ROLES)}")
        if len(password) < MIN_PASSWORD:
            raise ValueError(f"use at least {MIN_PASSWORD} characters")
        user = user.strip()  # the sign-in page ignores spaces around the name
        if not user:
            raise ValueError("enter a name")
        secret, stored = new_secret(), hash_password(password)
        with only_writer(self.path):
            self._load()
            if user in self.users:
                raise ValueError("that name is taken")
            self.users[user] = {"password": stored, "secret": secret, "role": role,
                                "last_step": 0, "fails": 0, "locked_until": 0}
            self._save()
        return secret

    def sign_in(self, user: str, password: str, code: str, now: float | None = None
                ) -> str | None:
        """The user's role if password and code are right, else None.

        Doesn't say which part was wrong. A code works once; five failures lock the account
        for five minutes. Unknown names and locked accounts cost the same work as a wrong
        password, so the time taken gives nothing away.
        """
        now = time.time() if now is None else now
        self._load()
        known = self.users.get(user)
        good = check_password(password, known["password"] if known else NOBODY)
        with only_writer(self.path):
            self._load()  # another visitor may have signed in or failed since
            role = self._decide(self.users.get(user), good, code, now)
            if self.users:
                self._save()
        return role

    @staticmethod
    def _decide(u: dict | None, good: bool, code: str, now: float) -> str | None:
        """Judge one attempt and note it in the account's record."""
        if u is None or now < u["locked_until"]:
            return None
        typed = code.strip().encode()  # bytes, because text with other digits can't be compared
        step = next((s for s in (int(now // STEP) + d for d in (0, -1, 1)) if s > u["last_step"]
                     and hmac.compare_digest(totp(u["secret"], s * STEP).encode(), typed)), None)
        if good and step is not None:
            u.update(last_step=step, fails=0)
            return u["role"]
        u["fails"] += 1
        if u["fails"] >= MAX_TRIES:
            u.update(fails=0, locked_until=now + LOCK_SECONDS)
        return None


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("command", choices=["add"])
    ap.add_argument("user")
    ap.add_argument("--role", choices=ROLES, default="reviewer")
    ap.add_argument("--file", default=str(FILE))
    args = ap.parse_args()
    try:
        secret = Accounts(args.file).add(args.user, getpass.getpass("New password: "), args.role)
    except ValueError as exc:
        ap.error(str(exc))
    uri = enrol_uri(args.user, secret)
    try:
        import qrcode

        qr = qrcode.QRCode(border=1)
        qr.add_data(uri)
        qr.print_ascii(invert=True)
    except ImportError:
        pass
    print(f"Scan this with an authenticator app, or type the key: {secret}")
    print(f"Account saved in {args.file}")


if __name__ == "__main__":
    main()
