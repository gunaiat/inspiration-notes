"""Private highlights on rendered note text, independent of Markdown and edit history."""

from contextlib import closing
import sqlite3
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app import notes, timestamps
from app.auth import require_user
from app.local_access import PrivateInputRoute, require_local_request

router = APIRouter(
    prefix="/api/annotations", tags=["annotations"], dependencies=[Depends(require_local_request)],
    route_class=PrivateInputRoute,
)


def _account(x_expected_account: str = Header(), owner: str = Depends(require_user)) -> str:
    return owner


Owner = Annotated[str, Depends(_account)]
Color = Literal["yellow", "green", "blue", "rose"]
_LIMIT = 500


class Appearance(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    kind: Literal["highlight", "underline"]
    color: Color
    comment: str = Field(max_length=2000, default="")
    favorite: bool = False

    @field_validator("comment")
    @classmethod
    def trim(cls, value: str) -> str:
        return value.strip()


class Create(Appearance):
    note_id: str = Field(min_length=1, max_length=64)
    note_updated_at: str = Field(min_length=1, max_length=64)
    # Offsets are UTF-16 units in the rendered body, never Markdown byte offsets.
    position: int = Field(ge=0, le=3_000_000)
    quote: str = Field(min_length=1, max_length=4000)
    prefix: str = Field(max_length=48)
    suffix: str = Field(max_length=48)
    unique_quote: bool

    @field_validator("quote")
    @classmethod
    def nonblank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Missing selection")
        return value


class Update(Appearance):
    revision: int = Field(ge=1)


class Search(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    query: str = Field(default="", max_length=200)
    color: Color | None = None
    filter: Literal["all", "favorite", "commented"] = "all"
    offset: int = Field(default=0, ge=0, le=100_000_000)


def _ensure(db: sqlite3.Connection):
    db.execute("""CREATE TABLE IF NOT EXISTS note_annotations (
        id TEXT PRIMARY KEY, note_id TEXT NOT NULL REFERENCES notes(id) ON DELETE CASCADE,
        note_updated_at TEXT NOT NULL, position INTEGER NOT NULL, quote TEXT NOT NULL,
        prefix TEXT NOT NULL, suffix TEXT NOT NULL, unique_quote INTEGER NOT NULL,
        kind TEXT NOT NULL, color TEXT NOT NULL, comment TEXT NOT NULL, favorite INTEGER NOT NULL,
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL, revision INTEGER NOT NULL
    )""")
    db.execute("CREATE INDEX IF NOT EXISTS annotations_note ON note_annotations(note_id, position)")


_JOIN = " FROM note_annotations a JOIN notes n ON n.id=a.note_id WHERE n.owner_id=?"
_SELECT = "SELECT a.*, n.title" + _JOIN


def _item(row: sqlite3.Row) -> dict:
    return {**dict(row), "favorite": bool(row["favorite"]), "unique_quote": bool(row["unique_quote"])}


def _get(db: sqlite3.Connection, owner: str, annotation_id: str) -> dict:
    row = db.execute(_SELECT + " AND a.id=?", (owner, annotation_id)).fetchone()
    if not row:
        raise HTTPException(404, "Annotation not found")
    return _item(row)


@router.get("")
def read_note(note_id: str, owner: Owner):
    with closing(notes._connect()) as db, db:
        _ensure(db)
        if not db.execute("SELECT 1 FROM notes WHERE id=? AND owner_id=?", (note_id, owner)).fetchone():
            raise HTTPException(404, "Note not found")
        rows = db.execute(_SELECT + " AND a.note_id=? ORDER BY a.position, a.created_at", (owner, note_id))
        return [_item(row) for row in rows]


@router.post("/search")
def search(payload: Search, owner: Owner):
    where = ""
    args = [owner]
    if term := payload.query.strip().lower():
        where += " AND (instr(lower(n.title),?) OR instr(lower(a.quote),?) OR instr(lower(a.comment),?))"
        args.extend([term] * 3)
    if payload.color:
        where += " AND a.color=?"
        args.append(payload.color)
    if payload.filter == "favorite":
        where += " AND a.favorite=1"
    elif payload.filter == "commented":
        where += " AND a.comment<>''"
    with closing(notes._connect()) as db, db:
        _ensure(db)
        db.execute("BEGIN")
        total = db.execute("SELECT count(*)" + _JOIN + where, args).fetchone()[0]
        rows = db.execute(
            _SELECT + where + " ORDER BY a.updated_at DESC,a.id LIMIT 24 OFFSET ?", [*args, payload.offset],
        )
        return {"total": total, "items": [_item(row) for row in rows]}


@router.post("", status_code=201)
def create(payload: Create, owner: Owner):
    with closing(notes._connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        _ensure(db)
        note = db.execute("SELECT updated_at FROM notes WHERE id=? AND owner_id=?", (payload.note_id, owner)).fetchone()
        if not note:
            raise HTTPException(404, "Note not found")
        if note["updated_at"] != payload.note_updated_at:
            raise HTTPException(409, "Note changed")
        if db.execute(
            "SELECT 1 FROM note_annotations WHERE note_id=? AND note_updated_at=? AND position=? AND quote=?",
            (payload.note_id, payload.note_updated_at, payload.position, payload.quote),
        ).fetchone():
            raise HTTPException(409, "Already annotated")
        if db.execute("SELECT count(*) FROM note_annotations WHERE note_id=?", (payload.note_id,)).fetchone()[0] >= _LIMIT:
            raise HTTPException(409, "Annotation limit")
        annotation_id = str(uuid4())
        now = timestamps.now()
        db.execute(
            """INSERT INTO note_annotations (
                id,note_id,note_updated_at,position,quote,prefix,suffix,unique_quote,kind,color,
                comment,favorite,created_at,updated_at,revision
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,1)""",
            (annotation_id, payload.note_id, payload.note_updated_at, payload.position, payload.quote,
             payload.prefix, payload.suffix, payload.unique_quote, payload.kind, payload.color,
             payload.comment, payload.favorite, now, now),
        )
        return _get(db, owner, annotation_id)


@router.put("/{annotation_id}")
def update(annotation_id: str, payload: Update, owner: Owner):
    with closing(notes._connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        _ensure(db)
        item = _get(db, owner, annotation_id)
        if payload.revision != item["revision"]:
            raise HTTPException(409, "Annotation changed")
        db.execute(
            """UPDATE note_annotations SET kind=?,color=?,comment=?,favorite=?,revision=revision+1,
               updated_at=? WHERE id=?""",
            (payload.kind, payload.color, payload.comment, payload.favorite,
             timestamps.next_timestamp(item["updated_at"]), annotation_id),
        )
        return _get(db, owner, annotation_id)


@router.delete("/{annotation_id}", status_code=204)
def remove(annotation_id: str, owner: Owner, revision: int = Query(ge=1)):
    with closing(notes._connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        _ensure(db)
        if revision != _get(db, owner, annotation_id)["revision"]:
            raise HTTPException(409, "Annotation changed")
        db.execute("DELETE FROM note_annotations WHERE id=?", (annotation_id,))
    return Response(status_code=204)
