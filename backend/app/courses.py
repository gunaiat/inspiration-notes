"""Private study courses with explicit note links and live video catalogue matches."""

from collections.abc import Iterator
from contextlib import closing, contextmanager
import hashlib
import json
import re
import sqlite3
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator
from starlette.concurrency import run_in_threadpool

from app import bilibili, note_versions, notes, platforms, timestamps
from app.auth import require_user
from app.local_access import PrivateInputRoute, require_local_request


def _account(x_expected_account: str = Header(), owner: str = Depends(require_user)) -> str:
    return owner


Owner = Annotated[str, Depends(_account)]
router = APIRouter(
    prefix="/api/courses", tags=["courses"], dependencies=[Depends(require_local_request)],
    route_class=PrivateInputRoute,
)
MAX_LESSONS = 500
_Id = Annotated[str, Field(min_length=1, max_length=64)]
_Title = Annotated[str, Field(min_length=1, max_length=200)]
_Ids = Annotated[list[_Id], Field(max_length=MAX_LESSONS)]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)


class Create(Input):
    title: _Title | None = None
    url: str | None = Field(None, min_length=1, max_length=2048, repr=False)
    note_ids: _Ids = Field(default_factory=list)

    @field_validator("url")
    @classmethod
    def video(cls, url: str | None) -> str | None:
        if url is None:
            return None
        if re.fullmatch("BV[A-Za-z0-9]{10}|av[1-9][0-9]{0,19}", url):
            url = "https://www.bilibili.com/video/" + url
        return platforms.validate_url(url)


class Edit(Input):
    expected_updated_at: _Id
    title: _Title | None = None
    note_ids: _Ids = Field(default_factory=list)
    order: _Ids | None = None


class Progress(Input):
    current: bool = False
    completed: bool | None = None


@contextmanager
def database(*, write: bool = False) -> Iterator[sqlite3.Connection]:
    with closing(notes._connect()) as db, db:
        note_versions.ensure(db)
        db.execute(
            """CREATE TABLE IF NOT EXISTS courses (
                id TEXT PRIMARY KEY, owner_id TEXT NOT NULL REFERENCES auth_users(id) ON DELETE CASCADE,
                title TEXT NOT NULL, url TEXT, updated_at TEXT NOT NULL,
                last_lesson_id TEXT REFERENCES course_lessons(id) ON DELETE SET NULL,
                summary_note_id TEXT REFERENCES notes(id) ON DELETE SET NULL
            )"""
        )
        db.execute("CREATE INDEX IF NOT EXISTS courses_owner ON courses(owner_id, updated_at)")
        # A pinned note follows its lifecycle. A remote lesson survives note deletion
        # and can pick up a new primary version or appear in the missing list.
        db.execute(
            """CREATE TABLE IF NOT EXISTS course_lessons (
                id TEXT PRIMARY KEY, course_id TEXT NOT NULL REFERENCES courses(id) ON DELETE CASCADE,
                rank INTEGER NOT NULL, title TEXT, url TEXT, completed INTEGER NOT NULL DEFAULT 0,
                note_id TEXT REFERENCES notes(id) ON DELETE CASCADE,
                CHECK ((url IS NOT NULL) != (note_id IS NOT NULL)),
                UNIQUE(course_id, url), UNIQUE(course_id, note_id)
            )"""
        )
        db.execute("CREATE INDEX IF NOT EXISTS lessons_pinned ON course_lessons(note_id)")
        if not db.in_transaction:
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        yield db


def _owned(db: sqlite3.Connection, owner: str, course_id: str, expected: str | None = None) -> sqlite3.Row:
    course = db.execute("SELECT * FROM courses WHERE id=? AND owner_id=?", (course_id, owner)).fetchone()
    if not course:
        raise HTTPException(404, "课程不存在。")
    if expected is not None and expected != course["updated_at"]:
        raise HTTPException(409, "课程已变更，请刷新后重试。")
    return course


def _matches(db: sqlite3.Connection, owner: str) -> dict[str, sqlite3.Row]:
    # Use the same URL normalisation as version comparison. A range-only note
    # cannot represent a whole lesson, even if it is marked as the primary note.
    matches = {}
    for row in db.execute(
        note_versions._SELECT + " AND (s.note_id IS NULL OR s.selection='') ORDER BY n.updated_at DESC,n.id", (owner,)
    ):
        url = note_versions.source_url(row["url"], row["legacy"])
        if url and (url not in matches or row["primary_url"] == url):
            matches[url] = row
    return matches


def _read(db: sqlite3.Connection, owner: str, courses: list[sqlite3.Row]) -> list[dict]:
    result = {row["id"]: {**dict(row), "lessons": []} for row in courses}
    if not result:
        return []
    sql = """SELECT l.*, n.id AS pinned, n.title AS pinned_title, n.updated_at
             FROM course_lessons l JOIN courses c ON c.id=l.course_id
             LEFT JOIN notes n ON n.id=l.note_id AND n.owner_id=c.owner_id
             WHERE c.owner_id=?"""
    params = [owner]
    if len(result) == 1:
        sql += " AND c.id=?"
        params.append(next(iter(result)))
    matches = None
    revisions = {key: [] for key in result}
    for row in db.execute(sql + " ORDER BY l.course_id,l.rank", params):
        course_id = row["course_id"]
        note_id, title, updated = row["pinned"], row["pinned_title"], row["updated_at"]
        if row["url"]:
            if matches is None:
                matches = _matches(db, owner)
            match = matches.get(row["url"])
            if match:
                note_id, title, updated = match["id"], match["title"], match["updated_at"]
        result[course_id]["lessons"].append(dict(
            id=row["id"], title=row["title"] or title, url=row["url"], note_id=note_id,
            note_title=title, completed=bool(row["completed"]),
        ))
        revisions[course_id].append((row["id"], note_id, updated))
    for key, course in result.items():
        del course["owner_id"]
        # Detect edits, deletions and primary switches even if the course itself didn't change.
        course["sources_version"] = hashlib.sha256(json.dumps(revisions[key]).encode()).hexdigest()
    return list(result.values())


def snapshot(db: sqlite3.Connection, owner: str, course_id: str, expected: str | None = None) -> dict:
    return _read(db, owner, [_owned(db, owner, course_id, expected)])[0]


@router.get("")
def list_courses(owner: Owner) -> list[dict]:
    with database() as db:
        courses = db.execute("SELECT * FROM courses WHERE owner_id=? ORDER BY updated_at DESC", (owner,)).fetchall()
        return _read(db, owner, courses)


@router.get("/{course_id}")
def get_course(course_id: str, owner: Owner) -> dict:
    with database() as db:
        return snapshot(db, owner, course_id)


async def _catalog(url: str) -> tuple[str, tuple[bilibili.Part, ...]]:
    try:
        title, parts = await platforms.course_catalog(url)
    except bilibili.VideoError as exc:
        raise HTTPException(422, str(exc)) from None
    if not parts:
        raise HTTPException(422, "未找到公开课时，请检查视频链接。")
    return title[:200], parts


def _append(db: sqlite3.Connection, owner: str, course_id: str,
            parts: tuple[bilibili.Part, ...], notes_to_add: list[str]) -> bool:
    existing = db.execute("SELECT rank,url,note_id FROM course_lessons WHERE course_id=?", (course_id,)).fetchall()
    urls = {row["url"] for row in existing}
    pinned = {row["note_id"] for row in existing}
    rank = max((row["rank"] for row in existing), default=-1) + 1
    rows = []
    for part in parts:
        url = part.url.removesuffix("?p=1")
        if url not in urls:
            rows.append((str(uuid4()), course_id, rank + len(rows), part.title[:200], url, None))
            urls.add(url)
    for note_id in dict.fromkeys(notes_to_add):
        if note_id in pinned:
            continue
        if not db.execute("SELECT 1 FROM notes WHERE id=? AND owner_id=?", (note_id, owner)).fetchone():
            raise HTTPException(404, "所选笔记不存在，请刷新后重试。")
        rows.append((str(uuid4()), course_id, rank + len(rows), None, None, note_id))
    if len(existing) + len(rows) > MAX_LESSONS:
        raise HTTPException(422, f"每门课程最多包含 {MAX_LESSONS} 节课。")
    db.executemany("INSERT INTO course_lessons (id,course_id,rank,title,url,note_id) VALUES (?,?,?,?,?,?)", rows)
    return bool(rows)


def _create(owner: str, payload: Create, title: str, parts: tuple[bilibili.Part, ...]) -> dict:
    with database(write=True) as db:
        course_id = str(uuid4())
        db.execute(
            "INSERT INTO courses(id,owner_id,title,url,updated_at) VALUES (?,?,?,?,?)",
            (course_id, owner, payload.title or title, payload.url, timestamps.now()),
        )
        _append(db, owner, course_id, parts, payload.note_ids)
        return snapshot(db, owner, course_id)


@router.post("", status_code=201)
async def create_course(payload: Create, owner: Owner) -> dict:
    if not payload.url and not payload.title:
        raise HTTPException(422, "请填写课程名称或视频链接。")
    title, parts = await _catalog(payload.url) if payload.url else ("", ())
    return await run_in_threadpool(_create, owner, payload, title, parts)


def touch(db: sqlite3.Connection, course: sqlite3.Row | dict) -> None:
    db.execute("UPDATE courses SET updated_at=? WHERE id=?",
               (timestamps.next_timestamp(course["updated_at"]), course["id"]))


@router.patch("/{course_id}")
def edit_course(course_id: str, payload: Edit, owner: Owner) -> dict:
    with database(write=True) as db:
        course = _owned(db, owner, course_id, payload.expected_updated_at)
        if payload.title:
            db.execute("UPDATE courses SET title=? WHERE id=?", (payload.title, course_id))
        if payload.order is not None:
            current = {row[0] for row in db.execute("SELECT id FROM course_lessons WHERE course_id=?", (course_id,))}
            keep = set(payload.order)
            if len(keep) != len(payload.order) or not keep <= current:
                raise HTTPException(409, "课时列表已变更，请刷新后重试。")
            db.executemany("DELETE FROM course_lessons WHERE course_id=? AND id=?",
                           ((course_id, key) for key in current - keep))
            db.executemany("UPDATE course_lessons SET rank=? WHERE course_id=? AND id=?",
                           ((rank, course_id, key) for rank, key in enumerate(payload.order)))
        if payload.note_ids:
            _append(db, owner, course_id, (), payload.note_ids)
        touch(db, course)
        return snapshot(db, owner, course_id)


def _sync(owner: str, course_id: str, expected: str, parts: tuple[bilibili.Part, ...]) -> dict:
    with database(write=True) as db:
        course = _owned(db, owner, course_id, expected)
        if _append(db, owner, course_id, parts, []):
            touch(db, course)
        return snapshot(db, owner, course_id)


@router.post("/{course_id}/sync")
async def sync_course(course_id: str, owner: Owner) -> dict:
    course = await run_in_threadpool(get_course, course_id, owner)
    if not course["url"]:
        raise HTTPException(422, "该课程没有关联公开视频。")
    _, parts = await _catalog(course["url"])
    return await run_in_threadpool(_sync, owner, course_id, course["updated_at"], parts)


@router.put("/{course_id}/lessons/{lesson_id}")
def progress(course_id: str, lesson_id: str, payload: Progress, owner: Owner) -> dict:
    with database(write=True) as db:
        course = _owned(db, owner, course_id)
        row = db.execute("SELECT completed FROM course_lessons WHERE course_id=? AND id=?",
                         (course_id, lesson_id)).fetchone()
        if row is None:
            raise HTTPException(404, "课时不存在。")
        changed = payload.completed is not None and payload.completed != row["completed"]
        if changed:
            db.execute("UPDATE course_lessons SET completed=? WHERE id=?", (payload.completed, lesson_id))
        if payload.current and course["last_lesson_id"] != lesson_id:
            db.execute("UPDATE courses SET last_lesson_id=? WHERE id=?", (lesson_id, course_id))
            changed = True
        if changed:
            touch(db, course)
        return snapshot(db, owner, course_id)


@router.delete("/{course_id}", status_code=204)
def delete_course(course_id: str, owner: Owner, expected_updated_at: str = Query(min_length=1, max_length=64)) -> Response:
    with database(write=True) as db:
        _owned(db, owner, course_id, expected_updated_at)
        db.execute("DELETE FROM courses WHERE id=? AND owner_id=?", (course_id, owner))
    return Response(status_code=204)
