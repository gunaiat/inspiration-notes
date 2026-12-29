"""Per-note edit history and per-account comparisons of the same video part."""

from contextlib import closing
import re
import sqlite3
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field

from app import media, note_sources, notes, video_cache
from app.auth import require_user
from app.local_access import PrivateInputRoute, require_local_request


def _account(x_expected_account: str = Header(), owner: str = Depends(require_user)) -> str:
    return owner  # require_user checks the expected account against the session.


router = APIRouter(
    prefix="/api/notes", tags=["versions"], dependencies=[Depends(require_local_request)],
    route_class=PrivateInputRoute,
)
Owner = Annotated[str, Depends(_account)]
_HISTORY_LIMIT = 50
_LEGACY_LINK = re.compile(r"视频来源：<([^>\r\n]{1,2048})>(?:\r?\n|\Z)")


class Restore(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    expected_updated_at: str = Field(min_length=1, max_length=64)


class Primary(Restore):
    primary: bool
    expected_primary_id: Annotated[str, Field(min_length=1, max_length=64)] | None


# Generation metrics belong to the note even if its task is later removed.
# Do not copy prompts, user preferences, transcripts or other accounts' usage.
_GENERATION = """
    INSERT OR IGNORE INTO note_generation
        (note_id, url, note_type, template_id, model, total_tokens, usage_incomplete, cached)
    SELECT n.id, t.url, t.note_type, t.template_id, t.model,
           CASE WHEN p.usage_incomplete=1 AND p.total_tokens=0 THEN NULL ELSE p.total_tokens END,
           coalesce(p.usage_incomplete, 0),
           coalesce(?, CASE WHEN t.message=? THEN 1 WHEN p.charged=1 THEN 0 END)
    FROM tasks t JOIN notes n ON n.id=t.note_id AND n.owner_id=t.owner_id
    LEFT JOIN video_progress p ON p.task_id=t.id
    WHERE t.status='completed'
"""


def ensure(db: sqlite3.Connection) -> None:
    note_sources._ensure_table(db)
    db.execute(
        """CREATE TABLE IF NOT EXISTS note_revisions (
            id TEXT PRIMARY KEY, note_id TEXT NOT NULL REFERENCES notes(id) ON DELETE CASCADE,
            updated_at TEXT NOT NULL, title TEXT NOT NULL, content TEXT NOT NULL,
            UNIQUE(note_id, updated_at)
        )"""
    )
    db.execute(
        """CREATE TABLE IF NOT EXISTS note_primary (
            owner_id TEXT NOT NULL, url TEXT NOT NULL,
            note_id TEXT UNIQUE NOT NULL REFERENCES notes(id) ON DELETE CASCADE,
            PRIMARY KEY(owner_id, url)
        )"""
    )
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='note_generation'").fetchone():
        return
    if not db.in_transaction:
        db.execute("BEGIN IMMEDIATE")
    db.execute(
        """CREATE TABLE IF NOT EXISTS note_generation (
            note_id TEXT PRIMARY KEY REFERENCES notes(id) ON DELETE CASCADE,
            url TEXT NOT NULL, note_type TEXT, template_id TEXT, model TEXT,
            total_tokens INTEGER, usage_incomplete INTEGER NOT NULL, cached INTEGER
        )"""
    )
    # Existing jobs have already been migrated by the application lifespan.
    # Older notes with no job or transcript still have their own edit history.
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='video_progress'").fetchone():
        db.execute(_GENERATION, (None, video_cache.HIT))


def record_generation(db: sqlite3.Connection, owner: str, note_id: str, task_id: str, *, cached: bool) -> None:
    """Called in the completion transaction after the task is linked to its new note."""
    ensure(db)
    db.execute(_GENERATION + " AND n.owner_id=? AND n.id=? AND t.id=?",
               (cached, video_cache.HIT, owner, note_id, task_id))


def source_url(url: str | None, content: str) -> str | None:
    if not url:
        # The library groups imported notes using the source line too. Accept
        # share parameters and mobile links, then validate and canonicalise locally.
        match = _LEGACY_LINK.match(content)
        if not match:
            return None
        url = match[1]
    try:
        canonical = media.validate_url(url)
    except ValueError:
        return None
    if canonical.startswith("https://www.bilibili.com/video/"):
        return canonical.removesuffix("?p=1")
    return None if canonical.startswith("https://b23.tv/") else canonical


def remember(db: sqlite3.Connection, old: notes.Note, new: notes.NoteInput) -> None:
    """Store the previous state in the same write transaction as the edit."""
    ensure(db)
    db.execute(
        "INSERT INTO note_revisions(id,note_id,updated_at,title,content) VALUES (?,?,?,?,?)",
        (str(uuid4()), old.id, old.updated_at, old.title, old.content),
    )
    db.execute(
        """DELETE FROM note_revisions WHERE id IN (
            SELECT id FROM note_revisions WHERE note_id=? ORDER BY updated_at DESC LIMIT -1 OFFSET ?
        )""", (old.id, _HISTORY_LIMIT),
    )
    # Legacy notes may be linked solely by their first line. Changing it must
    # never leave the note as primary for a different video.
    if source_url(None, old.content) != source_url(None, new.content):
        db.execute(
            """DELETE FROM note_primary WHERE note_id=?
               AND NOT EXISTS (SELECT 1 FROM note_sources WHERE note_id=?)
               AND NOT EXISTS (SELECT 1 FROM note_generation WHERE note_id=?)""",
            (old.id, old.id, old.id),
        )


_SELECT = """
    SELECT n.id, n.title, n.created_at, n.updated_at, coalesce(n.model,g.model) AS model,
           coalesce(s.url,g.url) AS url, coalesce(s.template_id,g.template_id) AS template_id,
           s.detail, s.prompt_version, g.note_type, g.total_tokens, g.usage_incomplete, g.cached,
           p.url AS primary_url,
           CASE WHEN s.url IS NULL AND g.url IS NULL THEN substr(n.content,1,2060) ELSE '' END AS legacy
    FROM notes n LEFT JOIN note_sources s ON s.note_id=n.id AND s.owner_id=n.owner_id
    LEFT JOIN note_generation g ON g.note_id=n.id
    LEFT JOIN note_primary p ON p.note_id=n.id AND p.owner_id=n.owner_id
    WHERE n.owner_id=?
"""


def _summary(row: sqlite3.Row) -> dict:
    item = dict(row)
    item["url"] = source_url(item["url"], item.pop("legacy"))
    item["primary"] = item.pop("primary_url") == item["url"] and item["url"] is not None
    item["usage_incomplete"] = bool(item["usage_incomplete"])
    if item["cached"] is not None:
        item["cached"] = bool(item["cached"])
    return item


def _current(db: sqlite3.Connection, owner: str, note_id: str) -> dict:
    row = db.execute(_SELECT + " AND n.id=?", (owner, note_id)).fetchone()
    if row is None:
        raise HTTPException(404, "Note not found")
    return _summary(row)


@router.get("/{note_id}/versions")
def versions(note_id: str, owner: Owner) -> dict:
    with closing(notes._connect()) as db, db:
        ensure(db)
        if not db.in_transaction:
            db.execute("BEGIN")
        current = _current(db, owner, note_id)
        group = [current]
        if current["url"]:
            others = db.execute(_SELECT + " AND n.id<>? ORDER BY n.updated_at DESC,n.id", (owner, note_id))
            group.extend(item for item in map(_summary, others) if item["url"] == current["url"])
        history = db.execute(
            "SELECT id, title, updated_at FROM note_revisions WHERE note_id=? ORDER BY updated_at DESC", (note_id,),
        )
        return {"versions": group, "history": [dict(row) for row in history]}


def _revision(db: sqlite3.Connection, owner: str, note_id: str, revision_id: str) -> dict:
    row = db.execute(
        """SELECT r.id, r.title, r.content, r.updated_at FROM note_revisions r
           JOIN notes n ON n.id=r.note_id WHERE r.id=? AND r.note_id=? AND n.owner_id=?""",
        (revision_id, note_id, owner),
    ).fetchone()
    if not row:
        raise HTTPException(404, "Revision not found")
    return dict(row)


@router.get("/{note_id}/versions/{revision_id}")
def revision(note_id: str, revision_id: str, owner: Owner) -> dict:
    with closing(notes._connect()) as db, db:
        ensure(db)
        return _revision(db, owner, note_id, revision_id)


@router.post("/{note_id}/versions/{revision_id}/restore", response_model_exclude_none=True)
def restore(note_id: str, revision_id: str, payload: Restore, owner: Owner) -> notes.Note:
    with closing(notes._connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        ensure(db)
        item = _revision(db, owner, note_id, revision_id)
        update = notes.NoteUpdate(
            title=item["title"], content=item["content"], expected_updated_at=payload.expected_updated_at,
        )
        return notes.update_saved(db, owner, note_id, update)


@router.put("/{note_id}/primary", status_code=204)
def set_primary(note_id: str, payload: Primary, owner: Owner) -> Response:
    with closing(notes._connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        ensure(db)
        current = _current(db, owner, note_id)
        url = current["url"]
        if not url:
            raise HTTPException(422, "Only video notes support a primary version")
        row = db.execute("SELECT note_id FROM note_primary WHERE owner_id=? AND url=?", (owner, url)).fetchone()
        previous = row[0] if row else None
        if (current["updated_at"] != payload.expected_updated_at or previous != payload.expected_primary_id
                or not payload.primary and previous != note_id):
            raise HTTPException(409, "Note or primary version changed")
        if payload.primary:
            db.execute(
                """INSERT INTO note_primary(owner_id,url,note_id) VALUES (?,?,?)
                   ON CONFLICT(owner_id,url) DO UPDATE SET note_id=excluded.note_id""",
                (owner, url, note_id),
            )
        else:
            db.execute("DELETE FROM note_primary WHERE owner_id=? AND note_id=?", (owner, note_id))
    return Response(status_code=204)
