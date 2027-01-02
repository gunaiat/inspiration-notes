"""Shared SQLite connection for local data."""

import os
from pathlib import Path
import sqlite3

DEFAULT_DATABASE = Path(__file__).resolve().parent.parent / "data" / "notes.sqlite3"


def database_path() -> Path:
    return Path(os.environ.get("INSPIRATION_NOTES_DB_PATH", str(DEFAULT_DATABASE)))


def connect(path: Path | None = None) -> sqlite3.Connection:
    path = path or database_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, timeout=10)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection
