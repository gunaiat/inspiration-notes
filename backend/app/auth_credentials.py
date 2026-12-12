"""Password derivation and the one-time, local administrator credential."""

import hashlib
import hmac
import os
from pathlib import Path
import re
import secrets
import sqlite3
from threading import BoundedSemaphore

from fastapi import HTTPException

from app.private_file import create_private_file


# OWASP's 32 MiB scrypt profile. Bound parallel work on the local server.
_HASH_SLOTS = BoundedSemaphore(2)
_PREFIX = "scrypt$32768$8$3$"


def _derive(password: str, salt: bytes) -> bytes:
    with _HASH_SLOTS:
        return hashlib.scrypt(
            password.encode("utf-8"), salt=salt, n=32768, r=8, p=3, maxmem=64 * 1024 * 1024, dklen=32
        )


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    return _PREFIX + salt.hex() + "$" + _derive(password, salt).hex()


def verify_password(password: str, encoded: str | None) -> bool:
    # Perform the same expensive operation for unknown and legacy accounts.
    match = re.fullmatch(re.escape(_PREFIX) + r"([0-9a-f]{32})\$([0-9a-f]{64})", encoded or "")
    salt = bytes.fromhex(match[1]) if match else bytes(16)
    derived = _derive(password, salt)
    return match is not None and hmac.compare_digest(derived, bytes.fromhex(match[2]))


def _setup_path(db: sqlite3.Connection) -> Path:
    return Path(db.execute("PRAGMA database_list").fetchone()["file"] + ".setup-token")


def setup_token(db: sqlite3.Connection, *, create: bool = False) -> bytes:
    """Called only while holding the database write lock and before any admin exists."""
    path = _setup_path(db)
    try:
        if not path.exists():
            if not create:
                return b""
            token = secrets.token_urlsafe(32).encode("ascii")
            create_private_file(path, token)
            db.execute("INSERT OR REPLACE INTO auth_setup VALUES(1, ?)", (hashlib.sha256(token).digest(),))
            return token

        # A file copied from another database cannot grant access.
        row = db.execute("SELECT token_digest FROM auth_setup WHERE id=1").fetchone()
        if row and not path.is_symlink() and path.is_file() and (os.name == "nt" or not path.stat().st_mode & 0o077):
            with path.open("rb") as file:
                token = file.read(44)
            if len(token) == 43 and hmac.compare_digest(hashlib.sha256(token).digest(), row[0]):
                return token
    except OSError:
        pass
    raise HTTPException(status_code=503, detail="Local setup credential unavailable")


def consume_setup_token(db: sqlite3.Connection) -> None:
    db.execute("DELETE FROM auth_setup")
    try:
        _setup_path(db).unlink()
    except OSError:
        raise HTTPException(status_code=503, detail="Local setup credential unavailable") from None
