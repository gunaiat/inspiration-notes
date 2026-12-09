"""Local, single-user note storage and HTTP endpoints."""

from contextlib import closing
from datetime import datetime, timedelta, timezone
from ipaddress import ip_address
import os
from pathlib import Path
import sqlite3
from urllib.parse import urlsplit
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from pydantic import BaseModel, Field, field_validator


def _is_local_host(host: str | None) -> bool:
    if not host:
        return False
    if host.lower() == "localhost":
        return True
    try:
        return ip_address(host).is_loopback
    except ValueError:
        return False


def _local_authority(value: str, *, origin: bool = False) -> bool:
    try:
        parsed = urlsplit(value if origin else f"//{value}")
        # Reading port validates its syntax and range.
        parsed.port
        return (
            (not origin or parsed.scheme in {"http", "https"})
            and parsed.username is None
            and parsed.password is None
            and not parsed.path
            and not parsed.query
            and not parsed.fragment
            and _is_local_host(parsed.hostname)
        )
    except ValueError:
        return False


def require_local_request(request: Request) -> None:
    """Restrict this unauthenticated prototype to local browser/API clients.

    This is not user authentication and must not be relied on behind a proxy.
    """
    origin = request.headers.get("origin")
    if (
        request.client is None
        or not _is_local_host(request.client.host)
        or not _local_authority(request.headers.get("host", ""))
        or (origin is not None and not _local_authority(origin, origin=True))
    ):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Local access only")


router = APIRouter(prefix="/api/notes", tags=["notes"], dependencies=[Depends(require_local_request)])
DEFAULT_DATABASE = Path(__file__).resolve().parent.parent / "data" / "notes.sqlite3"


class NoteInput(BaseModel):
    title: str = Field(min_length=1, max_length=200, strict=True)
    content: str = Field(max_length=1_000_000, strict=True)

    @field_validator("title", mode="before")
    @classmethod
    def trim_title(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value


class NoteUpdate(NoteInput):
    expected_updated_at: str = Field(min_length=1, max_length=64, strict=True)


class Note(NoteInput):
    id: str
    created_at: str
    updated_at: str


def _connect() -> sqlite3.Connection:
    path = Path(os.environ.get("INSPIRATION_NOTES_DB_PATH", str(DEFAULT_DATABASE)))
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, timeout=5)
    connection.row_factory = sqlite3.Row
    connection.execute(
        """CREATE TABLE IF NOT EXISTS notes (
            id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            content TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )"""
    )
    return connection


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _next_timestamp(previous: str) -> str:
    current = _now()
    if current > previous:
        return current
    # Preserve a unique, increasing version even if the system clock moves back
    # or two writes occur within the same clock tick.
    next_time = datetime.fromisoformat(previous.replace("Z", "+00:00")) + timedelta(microseconds=1)
    return next_time.isoformat(timespec="microseconds").replace("+00:00", "Z")


def _get_note(connection: sqlite3.Connection, note_id: str) -> Note:
    row = connection.execute("SELECT * FROM notes WHERE id = ?", (note_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Note not found")
    return Note(**dict(row))


@router.get("", response_model=list[Note])
def list_notes() -> list[Note]:
    with closing(_connect()) as connection:
        rows = connection.execute(
            "SELECT * FROM notes ORDER BY updated_at DESC, id DESC"
        ).fetchall()
        return [Note(**dict(row)) for row in rows]


@router.post("", response_model=Note, status_code=status.HTTP_201_CREATED)
def create_note(payload: NoteInput) -> Note:
    note_id = str(uuid4())
    timestamp = _now()
    with closing(_connect()) as connection, connection:
        connection.execute(
            "INSERT INTO notes (id, title, content, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
            (note_id, payload.title, payload.content, timestamp, timestamp),
        )
        return _get_note(connection, note_id)


@router.get("/{note_id}", response_model=Note)
def get_note(note_id: str) -> Note:
    with closing(_connect()) as connection:
        return _get_note(connection, note_id)


@router.put("/{note_id}", response_model=Note)
def update_note(note_id: str, payload: NoteUpdate) -> Note:
    with closing(_connect()) as connection, connection:
        existing = _get_note(connection, note_id)
        cursor = connection.execute(
            "UPDATE notes SET title = ?, content = ?, updated_at = ? WHERE id = ? AND updated_at = ?",
            (payload.title, payload.content, _next_timestamp(existing.updated_at), note_id, payload.expected_updated_at),
        )
        if cursor.rowcount == 0:
            _get_note(connection, note_id)  # Distinguish deletion from a conflicting edit.
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Note has changed since it was loaded")
        return _get_note(connection, note_id)


@router.delete("/{note_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_note(note_id: str, expected_updated_at: str = Query(min_length=1, max_length=64)) -> Response:
    with closing(_connect()) as connection, connection:
        cursor = connection.execute(
            "DELETE FROM notes WHERE id = ? AND updated_at = ?", (note_id, expected_updated_at)
        )
        if cursor.rowcount == 0:
            _get_note(connection, note_id)
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Note has changed since it was loaded")
    return Response(status_code=status.HTTP_204_NO_CONTENT)
