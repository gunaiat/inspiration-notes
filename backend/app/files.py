"""Private UTF-8 transcript files stored as original bytes in SQLite."""

from collections.abc import Iterator
from contextlib import closing, contextmanager
import re
import sqlite3
from typing import Annotated
from urllib.parse import quote, unquote
from uuid import uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response, status
from pydantic import BaseModel, Field

from app import timestamps
from app.auth import require_user
from app.database import connect
from app.local_access import require_local_request
from app.settings import upload_limit_mb

router = APIRouter(prefix="/api/files", tags=["files"], dependencies=[Depends(require_local_request)])

MAX_BYTES = 4 * 1024 * 1024
MAX_NAME = 180
MEDIA_TYPE = "application/octet-stream"
_FIELDS = "id, name, length(content) AS size, created_at, updated_at"
_UNSAFE_NAME = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f-\x9f\u061c\u200b\u200e\u200f\u2028-\u202e\u2066-\u2069\ufeff]')
_DEVICE = re.compile(r"(?:con|prn|aux|nul|conin\$|conout\$|(?:com|lpt)[1-9¹²³])", re.IGNORECASE)


class FileMetadata(BaseModel):
    id: str
    name: str
    size: int
    created_at: str
    updated_at: str


class RenameFile(BaseModel):
    name: str = Field(max_length=MAX_NAME, strict=True)
    expected_updated_at: str = Field(min_length=1, max_length=64, strict=True)


def _validate_name(name: str) -> None:
    stem, _, extension = name.rpartition(".")
    if (
        len(name) > MAX_NAME or name != name.strip() or not stem.replace(".", "").strip()
        or extension.lower() not in {"srt", "vtt", "txt"} or _UNSAFE_NAME.search(name)
        or _DEVICE.fullmatch(stem.partition(".")[0].rstrip())
    ):
        raise HTTPException(status_code=422, detail="Invalid transcript file name")


def _upload_name(x_file_name: str = Header(max_length=MAX_NAME * 12)) -> str:
    # unquote alone tolerates malformed percent escapes and unescaped characters.
    if not re.fullmatch(r"(?:[a-zA-Z0-9_.!~*'()-]|%[0-9a-fA-F]{2})+", x_file_name):
        raise HTTPException(status_code=422, detail="Invalid encoded file name")
    try:
        name = unquote(x_file_name, errors="strict")
    except UnicodeDecodeError:
        raise HTTPException(status_code=422, detail="Invalid UTF-8 file name") from None
    _validate_name(name)
    return name


async def _read_upload(request: Request, limit_mb: Annotated[int, Depends(upload_limit_mb)] = 4) -> bytearray:
    if request.headers.get("content-type", "").partition(";")[0].strip().lower() != MEDIA_TYPE:
        raise HTTPException(status_code=415, detail="Expected application/octet-stream")
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > min(MAX_BYTES, limit_mb * 1024 * 1024):
            raise HTTPException(status_code=413, detail="File exceeds upload limit",
                                headers={"X-Upload-Limit-MB": str(limit_mb)})
        data.extend(chunk)
    return data


@contextmanager
def _database() -> Iterator[sqlite3.Connection]:
    with closing(connect()) as db, db:
        db.execute(
            """CREATE TABLE IF NOT EXISTS files (
                id TEXT PRIMARY KEY,
                owner_id TEXT NOT NULL REFERENCES auth_users(id) ON DELETE CASCADE,
                name TEXT NOT NULL,
                content BLOB NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )"""
        )
        db.execute("CREATE INDEX IF NOT EXISTS files_owner_updated ON files(owner_id, updated_at DESC, id DESC)")
        yield db


def _lock_file(db: sqlite3.Connection, file_id: str, owner_id: str, expected: str) -> FileMetadata:
    # The version check and subsequent rename/delete share the write lock.
    db.execute("BEGIN IMMEDIATE")
    row = db.execute(
        f"SELECT {_FIELDS} FROM files WHERE id = ? AND owner_id = ?", (file_id, owner_id)
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="File not found")
    if row["updated_at"] != expected:
        raise HTTPException(status_code=409, detail="File has changed since it was loaded")
    return FileMetadata(**dict(row))


@router.get("")
def list_files(response: Response, owner_id: str = Depends(require_user)) -> list[FileMetadata]:
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Upload-Limit-MB"] = str(upload_limit_mb())
    with _database() as db:
        rows = db.execute(
            f"SELECT {_FIELDS} FROM files WHERE owner_id = ? ORDER BY updated_at DESC, id DESC", (owner_id,)
        )
        return [FileMetadata(**dict(row)) for row in rows]


@router.post("", status_code=status.HTTP_201_CREATED)
def upload_file(
    owner_id: str = Depends(require_user),
    name: str = Depends(_upload_name),
    data: bytearray = Depends(_read_upload),
) -> FileMetadata:
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise HTTPException(status_code=422, detail="Invalid UTF-8 text") from None
    if not text.strip() or re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]", text):
        raise HTTPException(status_code=422, detail="Expected non-empty text without binary data")

    timestamp = timestamps.now()
    file_id = str(uuid4())
    with _database() as db:
        db.execute(
            "INSERT INTO files (id, owner_id, name, content, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
            (file_id, owner_id, name, data, timestamp, timestamp),
        )
    return FileMetadata(id=file_id, name=name, size=len(data), created_at=timestamp, updated_at=timestamp)


@router.get("/{file_id}", response_class=Response)
def download_file(file_id: str, owner_id: str = Depends(require_user)) -> Response:
    with _database() as db:
        row = db.execute("SELECT name, content FROM files WHERE id = ? AND owner_id = ?", (file_id, owner_id)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="File not found")
    return Response(content=row["content"], media_type=MEDIA_TYPE, headers={
        "Content-Disposition": f"attachment; filename*=UTF-8''{quote(row['name'], safe='')}",
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "no-store",
    })


@router.patch("/{file_id}")
def rename_file(file_id: str, payload: RenameFile, owner_id: str = Depends(require_user)) -> FileMetadata:
    _validate_name(payload.name)
    with _database() as db:
        file = _lock_file(db, file_id, owner_id, payload.expected_updated_at)
        if file.name.rpartition(".")[2].lower() != payload.name.rpartition(".")[2].lower():
            raise HTTPException(status_code=422, detail="File extension cannot change")
        file.name = payload.name
        file.updated_at = timestamps.next_timestamp(file.updated_at)
        db.execute(
            "UPDATE files SET name = ?, updated_at = ? WHERE id = ? AND owner_id = ?",
            (file.name, file.updated_at, file_id, owner_id),
        )
    return file


@router.delete("/{file_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_file(
    file_id: str,
    expected_updated_at: str = Query(min_length=1, max_length=64),
    owner_id: str = Depends(require_user),
) -> Response:
    with _database() as db:
        _lock_file(db, file_id, owner_id, expected_updated_at)
        db.execute("DELETE FROM files WHERE id = ? AND owner_id = ?", (file_id, owner_id))
    return Response(status_code=status.HTTP_204_NO_CONTENT)
