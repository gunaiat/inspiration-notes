"""Account-scoped notes with an explicit import for local legacy data."""

from contextlib import closing
import sqlite3
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel, Field, field_validator

from app import model_http, timestamps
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


class NoteCreate(NoteInput):
    # Optional provenance for imported AI drafts. Never used for cache eligibility.
    model: str | None = None

    @field_validator("model")
    @classmethod
    def valid_model(cls, value: str | None) -> str | None:
        if value is not None and not model_http.valid_model_id(value):
            raise ValueError("Invalid model")
        return value


class Note(NoteCreate):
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
        if not {"owner_id", "model"} <= columns:
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                connection.execute(
                    """CREATE TABLE IF NOT EXISTS notes (
                        id TEXT PRIMARY KEY,
                        title TEXT NOT NULL,
                        content TEXT NOT NULL,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL,
                        owner_id TEXT,
                        model TEXT
                    )"""
                )
                columns = {row[1] for row in connection.execute("PRAGMA table_info(notes)")}
                if "owner_id" not in columns:
                    connection.execute("ALTER TABLE notes ADD COLUMN owner_id TEXT")
                if "model" not in columns:
                    connection.execute("ALTER TABLE notes ADD COLUMN model TEXT")
    except Exception:
        connection.close()
        raise
    return connection


def _get_note(connection: sqlite3.Connection, note_id: str, owner_id: str) -> Note:
    row = connection.execute(
        "SELECT id, title, content, created_at, updated_at, model FROM notes WHERE id = ? AND owner_id = ?",
        (note_id, owner_id),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Note not found")
    return Note(**dict(row))


@router.get("", response_model=list[Note], response_model_exclude_none=True)
def list_notes(owner_id: str = Depends(require_user)) -> list[Note]:
    with closing(_connect()) as connection:
        rows = connection.execute(
            "SELECT id, title, content, created_at, updated_at, model FROM notes WHERE owner_id = ? "
            "ORDER BY updated_at DESC, id DESC", (owner_id,)
        ).fetchall()
        return [Note(**dict(row)) for row in rows]


@router.post("", response_model=Note, response_model_exclude_none=True, status_code=status.HTTP_201_CREATED)
def create_note(payload: NoteCreate, owner_id: str = Depends(require_user)) -> Note:
    with closing(_connect()) as connection, connection:
        return insert_note(connection, payload, owner_id, model=payload.model)


def insert_note(connection: sqlite3.Connection, payload: NoteInput, owner_id: str, *, model: str | None = None) -> Note:
    note_id = str(uuid4())
    timestamp = timestamps.now()
    connection.execute(
        "INSERT INTO notes (id, title, content, created_at, updated_at, owner_id, model) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (note_id, payload.title, payload.content, timestamp, timestamp, owner_id, model),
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


@router.get("/{note_id}", response_model=Note, response_model_exclude_none=True)
def get_note(note_id: str, owner_id: str = Depends(require_user)) -> Note:
    with closing(_connect()) as connection:
        return _get_note(connection, note_id, owner_id)


@router.put("/{note_id}", response_model=Note, response_model_exclude_none=True)
def update_note(note_id: str, payload: NoteUpdate, owner_id: str = Depends(require_user)) -> Note:
    with closing(_connect()) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        return update_saved(connection, owner_id, note_id, payload)


def update_saved(connection: sqlite3.Connection, owner_id: str, note_id: str, payload: NoteUpdate) -> Note:
    """Edits and restores share one locked snapshot and optimistic version check."""
    from app import note_versions

    existing = _get_note(connection, note_id, owner_id)
    if existing.updated_at != payload.expected_updated_at:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Note has changed since it was loaded")
    if (existing.title, existing.content) == (payload.title, payload.content):
        return existing
    note_versions.remember(connection, existing, payload)
    connection.execute(
        "UPDATE notes SET title = ?, content = ?, updated_at = ? WHERE id = ? AND owner_id = ?",
        (payload.title, payload.content, timestamps.next_timestamp(existing.updated_at), note_id, owner_id),
    )
    return _get_note(connection, note_id, owner_id)


@router.delete("/{note_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_note(note_id: str, expected_updated_at: str = Query(min_length=1, max_length=64), owner_id: str = Depends(require_user)) -> Response:
    with closing(_connect()) as connection, connection:
        delete_saved(connection, owner_id, note_id, expected_updated_at)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


def delete_saved(connection: sqlite3.Connection, owner_id: str, note_id: str, expected_updated_at: str) -> None:
    """Delete the note and its job inside the caller's transaction, including bulk operations."""
    cursor = connection.execute(
        "DELETE FROM notes WHERE id = ? AND owner_id = ? AND updated_at = ?", (note_id, owner_id, expected_updated_at)
    )
    if cursor.rowcount == 0:
        _get_note(connection, note_id, owner_id)
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Note has changed since it was loaded")
    if (any(row["name"] == "note_id" for row in connection.execute("PRAGMA table_info(tasks)"))
            and connection.execute("SELECT 1 FROM tasks LIMIT 1").fetchone()):
        connection.execute("DELETE FROM tasks WHERE note_id=? AND owner_id=?", (note_id, owner_id))
