"""Folders and per-note organization, independent of content edits and cached video drafts."""

from contextlib import closing
import json
import re
import sqlite3
from tempfile import SpooledTemporaryFile
from typing import Annotated, Literal
from uuid import uuid4
from zipfile import ZIP_DEFLATED, ZipFile

from fastapi import APIRouter, Depends, Header, HTTPException, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator
from starlette.background import BackgroundTask

from app import note_versions, notes
from app.auth import require_user
from app.local_access import PrivateInputRoute, require_local_request


def _account(x_expected_account: str = Header(), owner: str = Depends(require_user)) -> str:
    # require_user compares this header with the current session.
    return owner


router = APIRouter(
    prefix="/api/organization", tags=["organization"], dependencies=[Depends(require_local_request)],
    route_class=PrivateInputRoute,
)
Owner = Annotated[str, Depends(_account)]
Identifier = Annotated[str, Field(min_length=1, max_length=64)]
Tag = Annotated[str, Field(min_length=1, max_length=30)]
_MAX_TAGS = 30


class _Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)


class FolderInput(_Input):
    name: str = Field(min_length=1, max_length=60)
    parent_id: Identifier | None = None

    @field_validator("name")
    @classmethod
    def valid_name(cls, name: str) -> str:
        if not name.isprintable() or "/" in name:
            raise ValueError("Invalid folder name")
        return name


class EditFolder(FolderInput):
    version: int = Field(ge=0)


class Selected(_Input):
    id: Identifier
    expected_updated_at: str = Field(min_length=1, max_length=64)
    revision: int = Field(ge=0)


class Selection(_Input):
    notes: list[Selected] = Field(min_length=1, max_length=500)

    @field_validator("notes")
    @classmethod
    def unique_notes(cls, selected: list[Selected]) -> list[Selected]:
        if len({note.id for note in selected}) != len(selected):
            raise ValueError("Select each note only once")
        return selected


class Changes(Selection):
    folder_id: Identifier | None = None
    favorite: bool | None = None
    pinned: bool | None = None
    tags: list[Tag] | None = Field(default=None, max_length=_MAX_TAGS)
    tag_mode: Literal["set", "add", "remove"] = "set"

    @field_validator("tags")
    @classmethod
    def valid_tags(cls, tags: list[str] | None) -> list[str] | None:
        if tags and any(not tag.isprintable() or re.search(r"[,，、]", tag) for tag in tags):
            raise ValueError("Invalid tag")
        return tags


def ensure(db: sqlite3.Connection) -> None:
    # No executescript: a video worker can already be inside a note insert transaction.
    db.execute(
        """CREATE TABLE IF NOT EXISTS library_folders (
            id TEXT PRIMARY KEY, owner_id TEXT NOT NULL REFERENCES auth_users(id) ON DELETE CASCADE,
            name TEXT NOT NULL, folded TEXT NOT NULL, parent_id TEXT REFERENCES library_folders(id),
            version INTEGER NOT NULL DEFAULT 0
        )"""
    )
    db.execute(
        """CREATE UNIQUE INDEX IF NOT EXISTS library_siblings
           ON library_folders(owner_id, coalesce(parent_id, ''), folded)"""
    )
    db.execute(
        """CREATE TABLE IF NOT EXISTS library_items (
            note_id TEXT PRIMARY KEY REFERENCES notes(id) ON DELETE CASCADE,
            folder_id TEXT REFERENCES library_folders(id),
            favorite INTEGER NOT NULL DEFAULT 0, pinned INTEGER NOT NULL DEFAULT 0,
            tags TEXT NOT NULL DEFAULT '[]', revision INTEGER NOT NULL DEFAULT 0
        )"""
    )
    db.execute("CREATE INDEX IF NOT EXISTS library_by_folder ON library_items(folder_id)")


def folder_exists(db: sqlite3.Connection, owner: str, folder_id: str) -> bool:
    ensure(db)
    return db.execute(
        "SELECT 1 FROM library_folders WHERE owner_id=? AND id=?", (owner, folder_id)
    ).fetchone() is not None


def _check_folder(db: sqlite3.Connection, owner: str, folder_id: str) -> None:
    if not folder_exists(db, owner, folder_id):
        raise HTTPException(404, "Folder not found")


def assign_folder(db: sqlite3.Connection, owner: str, note_id: str, folder_id: str) -> None:
    """The caller saves the new note and assigns its folder in one transaction."""
    _check_folder(db, owner, folder_id)
    changed = db.execute(
        """INSERT INTO library_items(note_id, folder_id, revision)
           SELECT id, ?, 1 FROM notes WHERE id=? AND owner_id=?
           ON CONFLICT(note_id) DO UPDATE SET folder_id=excluded.folder_id, revision=revision+1""",
        (folder_id, note_id, owner),
    )
    if not changed.rowcount:
        raise HTTPException(404, "Note not found")


_DESCENDANTS = """
    WITH RECURSIVE tree(id) AS (
        SELECT id FROM library_folders WHERE owner_id=? AND id=?
        UNION
        SELECT f.id FROM library_folders f JOIN tree ON f.parent_id=tree.id WHERE f.owner_id=?
    ) """


def folder_note_ids(db: sqlite3.Connection, owner: str, folder_id: str) -> list[str]:
    _check_folder(db, owner, folder_id)
    return [row[0] for row in db.execute(
        _DESCENDANTS + """SELECT n.id FROM notes n JOIN library_items i ON n.id=i.note_id
                           JOIN tree ON i.folder_id=tree.id WHERE n.owner_id=? ORDER BY n.updated_at DESC, n.id""",
        (owner, folder_id, owner, owner),
    )]


def _folders(db: sqlite3.Connection, owner: str) -> list[dict]:
    ensure(db)
    return [dict(row) for row in db.execute(
        "SELECT id, parent_id, name, version FROM library_folders WHERE owner_id=? ORDER BY folded, id", (owner,)
    )]


@router.get("/folders")
def folders(owner: Owner) -> list[dict]:
    with closing(notes._connect()) as db, db:
        return _folders(db, owner)


@router.get("")
def organization(owner: Owner) -> dict:
    with closing(notes._connect()) as db, db:
        note_versions.ensure(db)
        ensure(db)
        if not db.in_transaction:
            db.execute("BEGIN")
        items = []
        for row in db.execute(
            """SELECT n.id, i.folder_id, i.tags, i.pinned, i.favorite, i.revision,
                      coalesce(s.url, g.url, p.url) AS url, coalesce(s.template_id,g.template_id) AS template_id,
                      s.detail, s.prompt_version, p.note_id AS primary_id
               FROM notes n LEFT JOIN library_items i ON i.note_id=n.id
               LEFT JOIN note_sources s ON s.note_id=n.id AND s.owner_id=n.owner_id
               LEFT JOIN note_generation g ON g.note_id=n.id
               LEFT JOIN note_primary p ON p.note_id=n.id AND p.owner_id=n.owner_id
               WHERE n.owner_id=? AND coalesce(i.note_id,s.note_id,g.note_id,p.note_id) IS NOT NULL""", (owner,)
        ):
            item = dict(row)
            item["primary"] = item.pop("primary_id") is not None
            item.update(tags=json.loads(row["tags"] or "[]"), favorite=bool(row["favorite"]),
                        pinned=bool(row["pinned"]), revision=row["revision"] or 0)
            items.append(item)
        return {"folders": _folders(db, owner), "items": items}


def _save_folder(owner: str, payload: FolderInput, folder_id: str | None = None) -> dict:
    with closing(notes._connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        ensure(db)
        if payload.parent_id:
            _check_folder(db, owner, payload.parent_id)
            if folder_id and db.execute(
                _DESCENDANTS + "SELECT 1 FROM tree WHERE id=?", (owner, folder_id, owner, payload.parent_id)
            ).fetchone():
                raise HTTPException(409, "Folder cycle")
        try:
            if isinstance(payload, EditFolder):
                _check_folder(db, owner, folder_id)
                result = db.execute(
                    """UPDATE library_folders SET name=?, folded=?, parent_id=?, version=version+1
                       WHERE id=? AND owner_id=? AND version=?""",
                    (payload.name, payload.name.casefold(), payload.parent_id, folder_id, owner, payload.version),
                )
                if not result.rowcount:
                    raise HTTPException(409, "Folder changed")
            else:
                folder_id = str(uuid4())
                db.execute(
                    "INSERT INTO library_folders(id, owner_id, name, folded, parent_id) VALUES(?,?,?,?,?)",
                    (folder_id, owner, payload.name, payload.name.casefold(), payload.parent_id),
                )
        except sqlite3.IntegrityError:
            raise HTTPException(409, "Duplicate folder") from None
        return dict(db.execute(
            "SELECT id, parent_id, name, version FROM library_folders WHERE owner_id=? AND id=?", (owner, folder_id)
        ).fetchone())


@router.post("/folders", status_code=201)
def create_folder(payload: FolderInput, owner: Owner) -> dict:
    return _save_folder(owner, payload)


@router.put("/folders/{folder_id}")
def edit_folder(folder_id: str, payload: EditFolder, owner: Owner) -> dict:
    return _save_folder(owner, payload, folder_id)


@router.delete("/folders/{folder_id}", status_code=204)
def remove_folder(folder_id: str, version: int, owner: Owner) -> Response:
    with closing(notes._connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        _check_folder(db, owner, folder_id)
        folder = db.execute(
            "SELECT parent_id FROM library_folders WHERE owner_id=? AND id=? AND version=?", (owner, folder_id, version)
        ).fetchone()
        if not folder:
            raise HTTPException(409, "Folder changed")
        # Preserve every note. Removing a folder never silently removes children.
        if db.execute(
            "SELECT 1 FROM library_folders WHERE parent_id=? AND owner_id=?", (folder_id, owner)
        ).fetchone():
            raise HTTPException(409, "Folder has children")
        db.execute("UPDATE library_items SET folder_id=?, revision=revision+1 WHERE folder_id=?",
                   (folder["parent_id"], folder_id))
        db.execute("DELETE FROM library_folders WHERE owner_id=? AND id=?", (owner, folder_id))
    return Response(status_code=204)


def _item(db: sqlite3.Connection, owner: str, selected: Selected) -> dict:
    row = db.execute(
        """SELECT n.updated_at, i.* FROM notes n LEFT JOIN library_items i ON n.id=i.note_id
           WHERE n.id=? AND n.owner_id=?""", (selected.id, owner)
    ).fetchone()
    if row is None:
        raise HTTPException(404, "Note not found")
    if row["updated_at"] != selected.expected_updated_at or (row["revision"] or 0) != selected.revision:
        raise HTTPException(409, "Note changed")
    return dict(row)


def _merge_tags(old: list[str], changed: list[str], mode: str) -> list[str]:
    values = {tag.casefold(): tag for tag in old} if mode != "set" else {}
    for tag in changed:
        if mode == "remove":
            values.pop(tag.casefold(), None)
        else:
            values.setdefault(tag.casefold(), tag)
    if len(values) > _MAX_TAGS:
        raise HTTPException(422, "Too many tags")
    return list(values.values())


@router.patch("/notes", status_code=204)
def change_notes(payload: Changes, owner: Owner) -> Response:
    if "folder_id" not in payload.model_fields_set and payload.tags is None and payload.favorite is None and payload.pinned is None:
        raise HTTPException(422, "No changes")
    with closing(notes._connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        ensure(db)
        if payload.folder_id:
            _check_folder(db, owner, payload.folder_id)
        for selected in payload.notes:
            old = _item(db, owner, selected)
            folder = payload.folder_id if "folder_id" in payload.model_fields_set else old["folder_id"]
            tags = json.loads(old["tags"] or "[]")
            if payload.tags is not None:
                tags = _merge_tags(tags, payload.tags, payload.tag_mode)
            db.execute(
                """INSERT INTO library_items(note_id,folder_id,tags,favorite,pinned,revision)
                   VALUES (?,?,?,?,?,1)
                   ON CONFLICT(note_id) DO UPDATE SET folder_id=excluded.folder_id, tags=excluded.tags,
                       favorite=excluded.favorite, pinned=excluded.pinned, revision=revision+1""",
                (selected.id, folder, json.dumps(tags, ensure_ascii=False),
                 payload.favorite if payload.favorite is not None else bool(old["favorite"]),
                 payload.pinned if payload.pinned is not None else bool(old["pinned"])),
            )
    return Response(status_code=204)


@router.post("/delete", status_code=204)
def remove_notes(payload: Selection, owner: Owner) -> Response:
    with closing(notes._connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        ensure(db)
        for selected in payload.notes:
            _item(db, owner, selected)
            notes.delete_saved(db, owner, selected.id, selected.expected_updated_at)
    return Response(status_code=204)


@router.post("/export")
def export_notes(payload: Selection, owner: Owner) -> StreamingResponse:
    archive = SpooledTemporaryFile(max_size=2_000_000)
    try:
        with closing(notes._connect()) as db, db, ZipFile(archive, "w", ZIP_DEFLATED) as output:
            ensure(db)
            db.execute("BEGIN")
            for index, selected in enumerate(payload.notes, 1):
                _item(db, owner, selected)
                saved = notes._get_note(db, selected.id, owner)
                name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", saved.title).strip(". ")[:60] or "未命名"
                # The prefix also disambiguates repeated titles and Windows reserved names.
                output.writestr(f"{index:03d} - {name}.md", saved.content.encode("utf-8"))
        archive.seek(0)
    except BaseException:
        archive.close()
        raise
    return StreamingResponse(
        iter(lambda: archive.read(65536), b""), media_type="application/zip",
        headers={"Content-Disposition": "attachment; filename=notes.zip"}, background=BackgroundTask(archive.close),
    )
