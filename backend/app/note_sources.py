"""Video sources retained with an account's notes, independent of their tasks."""

from contextlib import closing
import re
import sqlite3
from typing import Literal

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field

from app import bilibili, notes
from app.auth import require_user
from app.local_access import PrivateInputRoute, require_local_request

router = APIRouter(
    prefix="/api/notes", tags=["notes"], dependencies=[Depends(require_local_request)], route_class=PrivateInputRoute
)
# The old reader also recognised av identifiers and links without a trailing slash.
_LEGACY_URL = r"https://www\.bilibili\.com/video/(?:BV[A-Za-z0-9]{10}|av[1-9][0-9]{0,19})/?(?:\?p=[1-9][0-9]{0,5})?"
_SOURCE_LINE = re.compile(rf"视频来源：<({_LEGACY_URL})>(?:\r?\n|\Z)")


class Source(BaseModel):
    url: str
    title: str
    duration: int
    transcript: str = Field(repr=False)
    kind: Literal["captions", "asr", "legacy"]
    template_id: str


def _ensure_table(db: sqlite3.Connection) -> None:
    db.execute(
        """CREATE TABLE IF NOT EXISTS note_sources (
            note_id TEXT PRIMARY KEY REFERENCES notes(id) ON DELETE CASCADE,
            owner_id TEXT NOT NULL,
            url TEXT NOT NULL,
            title TEXT NOT NULL,
            duration INTEGER NOT NULL,
            transcript TEXT NOT NULL,
            kind TEXT NOT NULL CHECK (kind IN ('captions', 'asr')),
            template_id TEXT NOT NULL
        )"""
    )


def save(
    db: sqlite3.Connection, owner_id: str, note_id: str, video: bilibili.Video,
    transcript: str, kind: str, template_id: str,
) -> None:
    """Insert in the caller's note transaction. Never retain temporary media URLs."""
    url = bilibili.validate_url(video.url)
    if not url.startswith("https://www.bilibili.com/video/BV"):
        raise ValueError("Expected a resolved Bilibili video")
    _ensure_table(db)
    result = db.execute(
        """INSERT INTO note_sources (note_id, owner_id, url, title, duration, transcript, kind, template_id)
           SELECT id, owner_id, ?, ?, ?, ?, ?, ? FROM notes WHERE id=? AND owner_id=?""",
        (url, video.title, video.duration, transcript, kind, template_id, note_id, owner_id),
    )
    if result.rowcount == 0:
        raise HTTPException(404, "Note not found")


def _legacy(db: sqlite3.Connection, owner_id: str, note_id: str) -> Source | None:
    # A linked job still identifies the original video even if the first line was edited.
    note = notes._get_note(db, note_id, owner_id)
    task = None
    columns = {row["name"] for row in db.execute("PRAGMA table_info(tasks)")}
    if {"owner_id", "note_id", "url", "title", "template_id"} <= columns:
        task = db.execute(
            "SELECT url, title, template_id FROM tasks WHERE owner_id=? AND note_id=?",
            (owner_id, note_id),
        ).fetchone()
    if task and re.fullmatch(_LEGACY_URL, task["url"]):
        return Source(
            url=bilibili.validate_url(task["url"]), title=task["title"] or note.title, duration=0,
            transcript="", kind="legacy", template_id=task["template_id"] or "",
        )
    match = _SOURCE_LINE.match(note.content)
    if match:
        return Source(
            url=bilibili.validate_url(match[1]), title=note.title, duration=0, transcript="", kind="legacy", template_id="",
        )
    return None


def get(owner_id: str, note_id: str, *, include_transcript: bool = True) -> Source | None:
    with closing(notes._connect()) as db:
        _ensure_table(db)
        row = db.execute(
            """SELECT s.url, s.title, s.duration, s.kind, s.template_id,
                      CASE WHEN ? THEN s.transcript ELSE '' END AS transcript
               FROM note_sources s JOIN notes n ON n.id=s.note_id AND n.owner_id=s.owner_id
               WHERE s.note_id=? AND s.owner_id=?""",
            (include_transcript, note_id, owner_id),
        ).fetchone()
        if row:
            return Source(**dict(row))
        return _legacy(db, owner_id, note_id)


@router.get("/{note_id}/source")
def get_source(note_id: str, x_expected_account: str = Header(), owner_id: str = Depends(require_user)) -> Source | None:
    return get(owner_id, note_id)
