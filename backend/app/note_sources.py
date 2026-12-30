"""Video sources retained with an account's notes, independent of their tasks."""

from contextlib import closing
import re
import sqlite3
from typing import Literal

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_serializer

from app import bilibili, media, notes
from app.auth import require_user
from app.local_access import PrivateInputRoute, require_local_request

router = APIRouter(
    prefix="/api/notes", tags=["notes"], dependencies=[Depends(require_local_request)], route_class=PrivateInputRoute
)
# The old reader also recognised av identifiers and links without a trailing slash.
_LEGACY_URL = r"https://www\.bilibili\.com/video/(?:BV[A-Za-z0-9]{10}|av[1-9][0-9]{0,19})/?(?:\?p=[1-9][0-9]{0,5})?"
_SOURCE_LINE = re.compile(rf"视频来源：<({_LEGACY_URL})>(?:\r?\n|\Z)")
_CUE = re.compile(r"^\[[0-9]{2}:[0-5][0-9]:[0-5][0-9]\]", re.M)


class Provenance(BaseModel):
    """Only display metadata and the approved time ranges, never staged file references."""
    material: Literal["media", "subtitle", "audio", ""] = ""
    author: str = ""
    cover: str = ""
    repairs: bilibili.Ranges = ()


class Source(BaseModel):
    url: str
    title: str
    duration: int
    transcript: str = Field(repr=False)
    kind: Literal["captions", "asr", "legacy"]
    template_id: str
    precise: bool = False
    version: int = 0
    detail: str | None = None
    prompt_version: int | None = None
    timestamps: bool = False
    selection: str = ""
    provenance: Provenance | None = None

    @model_serializer(mode="wrap")
    def serialize_source(self, handler):
        data = handler(self)
        if not self.provenance:
            data.pop("provenance", None)
        return data


class Correction(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    index: int = Field(ge=0)
    text: str = Field(min_length=1, max_length=bilibili.MAX_TRANSCRIPT_CHARS, repr=False)
    expected_version: int = Field(ge=0)

    @field_validator("text")
    @classmethod
    def caption_text(cls, text: str) -> str:
        if (not text.strip() or re.search(r"[\x00-\x08\x0a-\x1f\x7f\x85\u2028\u2029]", text)
                or re.search(r"\[(?:[0-9]{2}:)?[0-9]{2}:[0-9]{2}\]", text)):
            raise ValueError("Only the text of a single caption may be changed")
        return text.strip()


def _ensure_table(db: sqlite3.Connection) -> None:
    columns = {row["name"] for row in db.execute("PRAGMA table_info(note_sources)")}
    if {"precise", "version", "detail", "prompt_version", "timestamps", "selection", "provenance"} <= columns:
        return
    # Migrate under the same lock as the note insert. Never commit the caller's transaction.
    if not db.in_transaction:
        db.execute("BEGIN IMMEDIATE")
    db.execute(
        """CREATE TABLE IF NOT EXISTS note_sources (
            note_id TEXT PRIMARY KEY REFERENCES notes(id) ON DELETE CASCADE,
            owner_id TEXT NOT NULL,
            url TEXT NOT NULL,
            title TEXT NOT NULL,
            duration INTEGER NOT NULL,
            transcript TEXT NOT NULL,
            kind TEXT NOT NULL CHECK (kind IN ('captions', 'asr')),
            template_id TEXT NOT NULL,
            precise INTEGER NOT NULL DEFAULT 0,
            version INTEGER NOT NULL DEFAULT 0,
            detail TEXT,
            prompt_version INTEGER,
            timestamps INTEGER NOT NULL DEFAULT 0,
            selection TEXT NOT NULL DEFAULT '',
            provenance TEXT
        )"""
    )
    columns = {row["name"] for row in db.execute("PRAGMA table_info(note_sources)")}
    if "precise" not in columns:
        db.execute("ALTER TABLE note_sources ADD COLUMN precise INTEGER NOT NULL DEFAULT 0")
    if "version" not in columns:
        db.execute("ALTER TABLE note_sources ADD COLUMN version INTEGER NOT NULL DEFAULT 0")
    if "detail" not in columns:
        db.execute("ALTER TABLE note_sources ADD COLUMN detail TEXT")
    if "prompt_version" not in columns:
        db.execute("ALTER TABLE note_sources ADD COLUMN prompt_version INTEGER")
    if "timestamps" not in columns:
        db.execute("ALTER TABLE note_sources ADD COLUMN timestamps INTEGER NOT NULL DEFAULT 0")
    if "selection" not in columns:
        db.execute("ALTER TABLE note_sources ADD COLUMN selection TEXT NOT NULL DEFAULT ''")
    if "provenance" not in columns:
        db.execute("ALTER TABLE note_sources ADD COLUMN provenance TEXT")


def save(
    db: sqlite3.Connection, owner_id: str, note_id: str, video: bilibili.Video,
    transcript: str, kind: str, template_id: str, *, precise: bool = False,
    detail: str | None = None, prompt_version: int | None = None, timestamps: bool = False, selection: str = "",
    provenance: Provenance | None = None,
) -> None:
    """Insert in the caller's note transaction. Never retain temporary media URLs."""
    # A private attachment can be used even if a public share link cannot be expanded.
    url = media.validate_url(video.url) if provenance and provenance.material else media.resolved(video.url)
    _ensure_table(db)
    result = db.execute(
        """INSERT INTO note_sources (note_id, owner_id, url, title, duration, transcript, kind, template_id, precise,
           detail, prompt_version, timestamps, selection, provenance)
           SELECT id, owner_id, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ? FROM notes WHERE id=? AND owner_id=?""",
        (url, video.title, video.duration, transcript, kind, template_id, precise and kind == "asr",
         detail, prompt_version, timestamps, selection, provenance.model_dump_json() if provenance else None,
         note_id, owner_id),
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
    with closing(notes._connect()) as db, db:
        _ensure_table(db)
        row = db.execute(
            """SELECT s.url, s.title, s.duration, s.kind, s.template_id, s.precise, s.version, s.detail, s.prompt_version, s.timestamps, s.selection,
                      s.provenance, CASE WHEN ? THEN s.transcript ELSE '' END AS transcript
               FROM note_sources s JOIN notes n ON n.id=s.note_id AND n.owner_id=s.owner_id
               WHERE s.note_id=? AND s.owner_id=?""",
            (include_transcript, note_id, owner_id),
        ).fetchone()
        if row:
            data = dict(row)
            if data["provenance"]:
                data["provenance"] = Provenance.model_validate_json(data["provenance"])
            return Source(**data)
        return _legacy(db, owner_id, note_id)


@router.get("/{note_id}/source")
def get_source(note_id: str, x_expected_account: str = Header(), owner_id: str = Depends(require_user)) -> Source | None:
    return get(owner_id, note_id)


@router.patch("/{note_id}/source")
def correct_source(
    note_id: str, payload: Correction, x_expected_account: str = Header(), owner_id: str = Depends(require_user),
) -> Source:
    source = get(owner_id, note_id)
    if not source or not source.transcript:
        raise HTTPException(404, "Source unavailable")
    if source.version != payload.expected_version:
        raise HTTPException(409, "Source changed")

    # Match the reader's stable chronological order, including duplicate start times.
    # Older ASR cues may span several lines; replace the whole cue, never its timestamp.
    text = source.transcript
    cues = list(_CUE.finditer(text))
    if payload.index >= len(cues) or cues[0].start() != 0:
        raise HTTPException(422, "Caption unavailable")
    index = sorted(range(len(cues)), key=lambda i: cues[i][0])[payload.index]
    end = cues[index + 1].start() if index + 1 < len(cues) else len(text)
    updated = text[:cues[index].end()] + " " + payload.text + ("\n" if end < len(text) else "") + text[end:]
    if len(updated) > bilibili.MAX_TRANSCRIPT_CHARS:
        raise HTTPException(422, "Transcript too long")
    with closing(notes._connect()) as db, db:
        result = db.execute(
            """UPDATE note_sources SET transcript=?, version=version+1
               WHERE note_id=? AND owner_id=? AND version=?""",
            (updated, note_id, owner_id, payload.expected_version),
        )
        if not result.rowcount:
            raise HTTPException(409, "Source changed")
    return source.model_copy(update={"transcript": updated, "version": source.version + 1})
