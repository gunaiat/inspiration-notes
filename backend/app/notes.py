"""Account-scoped notes with an explicit import for local legacy data."""

from contextlib import closing
from datetime import datetime, timedelta, timezone
import sqlite3
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel, Field, field_validator

from app.auth import require_user
from app.database import connect
from app.local_access import require_local_request

router = APIRouter(prefix="/api/notes", tags=["notes"], dependencies=[Depends(require_local_request)])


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
    connection = connect()
    connection.row_factory = sqlite3.Row
    # Previous versions created this table without an owner. Migrate under a
    # write lock and check again after obtaining it, so concurrent requests do
    # not race to add the column. Existing rows stay unclaimed until import.
    try:
        columns = {row[1] for row in connection.execute("PRAGMA table_info(notes)")}
        if "owner_id" not in columns:
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                connection.execute(
                    """CREATE TABLE IF NOT EXISTS notes (
                        id TEXT PRIMARY KEY,
                        title TEXT NOT NULL,
                        content TEXT NOT NULL,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL,
                        owner_id TEXT
                    )"""
                )
                columns = {row[1] for row in connection.execute("PRAGMA table_info(notes)")}
                if "owner_id" not in columns:
                    connection.execute("ALTER TABLE notes ADD COLUMN owner_id TEXT")
    except Exception:
        connection.close()
        raise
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


def _get_note(connection: sqlite3.Connection, note_id: str, owner_id: str) -> Note:
    row = connection.execute(
        "SELECT id, title, content, created_at, updated_at FROM notes WHERE id = ? AND owner_id = ?",
        (note_id, owner_id),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Note not found")
    return Note(**dict(row))


@router.get("", response_model=list[Note])
def list_notes(owner_id: str = Depends(require_user)) -> list[Note]:
    with closing(_connect()) as connection:
        rows = connection.execute(
            "SELECT id, title, content, created_at, updated_at FROM notes WHERE owner_id = ? "
            "ORDER BY updated_at DESC, id DESC", (owner_id,)
        ).fetchall()
        return [Note(**dict(row)) for row in rows]


@router.post("", response_model=Note, status_code=status.HTTP_201_CREATED)
def create_note(payload: NoteInput, owner_id: str = Depends(require_user)) -> Note:
    note_id = str(uuid4())
    timestamp = _now()
    with closing(_connect()) as connection, connection:
        connection.execute(
            "INSERT INTO notes (id, title, content, created_at, updated_at, owner_id) VALUES (?, ?, ?, ?, ?, ?)",
            (note_id, payload.title, payload.content, timestamp, timestamp, owner_id),
        )
        return _get_note(connection, note_id, owner_id)


@router.get("/legacy-count")
def count_legacy_notes(owner_id: str = Depends(require_user)) -> dict[str, int]:
    with closing(_connect()) as connection:
        return {"count": connection.execute("SELECT COUNT(*) FROM notes WHERE owner_id IS NULL").fetchone()[0]}


@router.post("/import-legacy")
def import_legacy_notes(owner_id: str = Depends(require_user)) -> dict[str, int]:
    with closing(_connect()) as connection, connection:
        cursor = connection.execute("UPDATE notes SET owner_id = ? WHERE owner_id IS NULL", (owner_id,))
        return {"imported": cursor.rowcount}


@router.get("/{note_id}", response_model=Note)
def get_note(note_id: str, owner_id: str = Depends(require_user)) -> Note:
    with closing(_connect()) as connection:
        return _get_note(connection, note_id, owner_id)


@router.put("/{note_id}", response_model=Note)
def update_note(note_id: str, payload: NoteUpdate, owner_id: str = Depends(require_user)) -> Note:
    with closing(_connect()) as connection, connection:
        existing = _get_note(connection, note_id, owner_id)
        cursor = connection.execute(
            "UPDATE notes SET title = ?, content = ?, updated_at = ? WHERE id = ? AND owner_id = ? AND updated_at = ?",
            (payload.title, payload.content, _next_timestamp(existing.updated_at), note_id, owner_id, payload.expected_updated_at),
        )
        if cursor.rowcount == 0:
            _get_note(connection, note_id, owner_id)  # Distinguish deletion from a conflicting edit.
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Note has changed since it was loaded")
        return _get_note(connection, note_id, owner_id)


@router.delete("/{note_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_note(note_id: str, expected_updated_at: str = Query(min_length=1, max_length=64), owner_id: str = Depends(require_user)) -> Response:
    with closing(_connect()) as connection, connection:
        cursor = connection.execute(
            "DELETE FROM notes WHERE id = ? AND owner_id = ? AND updated_at = ?", (note_id, owner_id, expected_updated_at)
        )
        if cursor.rowcount == 0:
            _get_note(connection, note_id, owner_id)
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Note has changed since it was loaded")
    return Response(status_code=status.HTTP_204_NO_CONTENT)
