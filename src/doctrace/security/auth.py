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
import os
import secrets
import struct
import time
from pathlib import Path
from urllib.parse import quote

ROLES = ("reviewer", "lead")
STEP = 30  # seconds per code
MAX_TRIES, LOCK_SECONDS = 5, 300
MIN_PASSWORD = 10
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
        self.users: dict[str, dict] = (json.loads(self.path.read_text())
                                       if self.path.exists() else {})

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            json.dump(self.users, fh, indent=1)
        tmp.replace(self.path)

    def add(self, user: str, password: str, role: str = "reviewer") -> str:
        """Create an account; returns the authenticator secret, shown once."""
        if role not in ROLES:
            raise ValueError(f"role must be one of {', '.join(ROLES)}")
        if len(password) < MIN_PASSWORD:
            raise ValueError(f"use at least {MIN_PASSWORD} characters")
        if user in self.users:
            raise ValueError("that name is taken")
        secret = new_secret()
        self.users[user] = {"password": hash_password(password), "secret": secret, "role": role,
                            "last_step": 0, "fails": 0, "locked_until": 0}
        self._save()
        return secret

    def sign_in(self, user: str, password: str, code: str, now: float | None = None
                ) -> str | None:
        """The user's role if password and code are right, else None.

        Doesn't say which part was wrong. A code works once; five failures lock the account
        for five minutes.
        """
        now = time.time() if now is None else now
        u = self.users.get(user)
        if u is None:
            hash_password(password)  # same work for unknown names, so timing gives nothing away
            return None
        if now < u["locked_until"]:
            return None
        good = check_password(password, u["password"])
        step = next((s for s in (int(now // STEP) + d for d in (0, -1, 1)) if s > u["last_step"]
                     and hmac.compare_digest(totp(u["secret"], s * STEP), code.strip())), None)
        if good and step is not None:
            u.update(last_step=step, fails=0)
            self._save()
            return u["role"]
        u["fails"] += 1
        if u["fails"] >= MAX_TRIES:
            u.update(fails=0, locked_until=now + LOCK_SECONDS)
        self._save()
        return None


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("command", choices=["add"])
    ap.add_argument("user")
    ap.add_argument("--role", choices=ROLES, default="reviewer")
    ap.add_argument("--file", default="var/accounts.json")
    args = ap.parse_args()
    secret = Accounts(args.file).add(args.user, getpass.getpass("New password: "), args.role)
    uri = enrol_uri(args.user, secret)
    try:
        import qrcode

        qr = qrcode.QRCode(border=1)
        qr.add_data(uri)
        qr.print_ascii(invert=True)
    except ImportError:
        pass
    print(f"Scan this with an authenticator app, or type the key: {secret}")


if __name__ == "__main__":
    main()
