"""Account-scoped video jobs and previously bookmarked links."""

from contextlib import closing
from datetime import datetime, timezone
import re
import sqlite3
from time import time
from typing import Literal
from urllib.parse import urlsplit
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, Field, field_validator

from app import note_versions, platforms, task_activity
from app.auth import require_user
from app.database import connect
from app.local_access import require_local_request

router = APIRouter(prefix="/api/tasks", tags=["tasks"], dependencies=[Depends(require_local_request)])
_HOSTS = {"bilibili.com", "www.bilibili.com", "m.bilibili.com"}
_VIDEO_PATH = re.compile(r"/video/(?:BV[a-zA-Z0-9]{10}|av[1-9][0-9]*)/?", re.ASCII)


class TaskInput(BaseModel):
    url: str = Field(strict=True, min_length=1, max_length=2048)

    @field_validator("url", mode="before")
    @classmethod
    def trim_url(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value

    @field_validator("url")
    @classmethod
    def validate_url(cls, value: str) -> str:
        # Reject ambiguous URL spellings before parsing: urlsplit otherwise
        # silently removes certain control characters. No network is accessed.
        if any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in value) or "\\" in value:
            raise ValueError("Invalid Bilibili video URL")
        try:
            parsed = urlsplit(value)
        except ValueError:
            raise ValueError("Invalid Bilibili video URL") from None
        if parsed.netloc.lower() not in _HOSTS and platforms.platform(value) != "bilibili":
            return platforms.validate_url(value)
        # Exact netloc matching excludes credentials, explicit ports and hosts
        # such as bilibili.com.attacker.example.
        if parsed.scheme.lower() not in {"http", "https"} or parsed.netloc.lower() not in _HOSTS or not _VIDEO_PATH.fullmatch(parsed.path):
            raise ValueError("Invalid Bilibili video URL")
        return value


class Task(BaseModel):
    id: str
    url: str
    status: Literal["awaiting_integration", "resolving", "transcribing", "generating", "completed", "failed", "cancelled", "paused"]
    created_at: str
    title: str | None = None
    model: str | None = None
    note_type: str | None = None
    template_id: str | None = None
    note_id: str | None = None
    message: str | None = None
    resumable: bool | None = None
    elapsed_seconds: int | None = None
    completed_asr: int | None = None
    completed_chapters: int | None = None
    total_tokens: int | None = None
    usage_incomplete: bool | None = None
    stages: list[task_activity.Stage] | None = None
    asr_model: str | None = None
    error_code: str | None = None
    needs_file: bool | None = None
    batch: bool | None = None


# Old clients left this exact marker when a completed task lost its note.
# Use SQLite IS so tasks with a null message still survive the negated condition.
_DELETED_NOTE = "status='completed' AND note_id IS NULL AND message IS '笔记已删除'"
_SELECT = f"""
    SELECT id, url, status, created_at, title, model, note_type, template_id, note_id, message,
           elapsed, running_since, completed_asr, completed_chapters, total_tokens, usage_incomplete,
           a.history, a.started, a.asr_model,
           EXISTS(SELECT 1 FROM video_batch_items WHERE task_id=tasks.id) AS in_batch,
           EXISTS(SELECT 1 FROM video_checkpoints WHERE task_id=tasks.id AND stage='attachment') AS has_attachment,
           EXISTS(SELECT 1 FROM video_checkpoints WHERE task_id=tasks.id AND stage='source') AS has_source
    FROM tasks LEFT JOIN video_progress p ON id=p.task_id LEFT JOIN video_activity a ON id=a.task_id
    WHERE status != 'queued' AND NOT ({_DELETED_NOTE})
"""
ACTIVE = ("resolving", "transcribing", "generating")


def purge_deleted_notes(db: sqlite3.Connection) -> None:
    """Remove legacy placeholders and their progress in the startup transaction."""
    # On a fresh install auth_users is created on first login. SQLite requires
    # that parent table to exist even when deleting from an empty child table.
    if db.execute("SELECT 1 FROM tasks LIMIT 1").fetchone():
        db.execute(f"DELETE FROM tasks WHERE {_DELETED_NOTE}")


def _task(row: sqlite3.Row) -> Task:
    task = Task(**dict(row))
    if row["elapsed"] is not None:
        live = max(0, time() - row["running_since"]) if row["running_since"] is not None else 0
        task.elapsed_seconds = int(row["elapsed"] + live)
        task.resumable = task.status in ("failed", "cancelled", "paused")
        if row["in_batch"]:
            task.batch = True
        if task.resumable and (task.url.startswith("local-media://") or row["has_attachment"]) and not row["has_source"]:
            task.needs_file = True
        if row["history"]:
            task.stages = task_activity.stages(row)
        if task.status == "failed":
            task.error_code = task_activity.failure(task.message or "", task.stages[-1].stage if task.stages else "")
    return task


def _connect() -> sqlite3.Connection:
    connection = connect()
    try:
        connection.execute(
            """CREATE TABLE IF NOT EXISTS tasks (
                id TEXT PRIMARY KEY,
                owner_id TEXT NOT NULL REFERENCES auth_users(id) ON DELETE CASCADE,
                url TEXT NOT NULL,
                status TEXT NOT NULL,
                created_at TEXT NOT NULL
            )"""
        )
        connection.execute("CREATE INDEX IF NOT EXISTS tasks_owner_created ON tasks(owner_id, created_at DESC, id DESC)")
        # Waiting jobs have encrypted checkpoints but only appear in the batch UI until claimed.
        connection.execute(
            """CREATE TABLE IF NOT EXISTS video_batch_items (
                task_id TEXT PRIMARY KEY REFERENCES tasks(id) ON DELETE CASCADE,
                batch_id TEXT NOT NULL, position INTEGER NOT NULL, folder_id TEXT,
                paused INTEGER NOT NULL DEFAULT 0, cache_only INTEGER NOT NULL,
                UNIQUE(batch_id, position)
            )"""
        )
        # Keep old bookmarks and jobs without checkpoints readable with their original fields.
        connection.execute(
            """CREATE TABLE IF NOT EXISTS video_progress (
                task_id TEXT PRIMARY KEY REFERENCES tasks(id) ON DELETE CASCADE,
                elapsed REAL NOT NULL DEFAULT 0,
                running_since REAL,
                charged INTEGER NOT NULL DEFAULT 0,
                completed_asr INTEGER NOT NULL DEFAULT 0,
                completed_chapters INTEGER NOT NULL DEFAULT 0,
                total_tokens INTEGER NOT NULL DEFAULT 0,
                usage_incomplete INTEGER NOT NULL DEFAULT 0
            )"""
        )
        connection.execute(
            """CREATE TABLE IF NOT EXISTS video_checkpoints (
                task_id TEXT NOT NULL REFERENCES video_progress(task_id) ON DELETE CASCADE,
                stage TEXT NOT NULL,
                part INTEGER NOT NULL,
                ciphertext BLOB NOT NULL,
                PRIMARY KEY(task_id, stage, part)
            )"""
        )
        task_activity.ensure(connection)
        extras = {"title", "model", "note_type", "template_id", "note_id", "message"}
        if extras - {row["name"] for row in connection.execute("PRAGMA table_info(tasks)")}:
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                columns = {row["name"] for row in connection.execute("PRAGMA table_info(tasks)")}
                for column in sorted(extras - columns):
                    connection.execute(f"ALTER TABLE tasks ADD COLUMN {column} TEXT")
                if "model" not in columns:
                    # Recover actual generation models only where the linked note recorded one.
                    note_columns = {row["name"] for row in connection.execute("PRAGMA table_info(notes)")}
                    if {"id", "owner_id", "model"} <= note_columns:
                        connection.execute(
                            """UPDATE tasks SET model=(
                                SELECT n.model FROM notes n WHERE n.id=tasks.note_id AND n.owner_id=tasks.owner_id
                            ) WHERE status='completed' AND note_id IS NOT NULL"""
                        )
    except Exception:
        connection.close()
        raise
    return connection


@router.get("", response_model=list[Task], response_model_exclude_none=True)
def list_tasks(owner_id: str = Depends(require_user)) -> list[Task]:
    with closing(_connect()) as connection:
        rows = connection.execute(
            _SELECT + " AND owner_id = ? ORDER BY created_at DESC, id DESC",
            (owner_id,),
        ).fetchall()
        return [_task(row) for row in rows]


@router.get("/{task_id}", response_model_exclude_none=True)
def get_task(task_id: str, owner_id: str = Depends(require_user)) -> Task:
    with closing(_connect()) as connection:
        row = connection.execute(
            _SELECT + " AND id = ? AND owner_id = ?", (task_id, owner_id)
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Task not found")
    return _task(row)


@router.post("", response_model=Task, response_model_exclude_none=True, status_code=status.HTTP_201_CREATED)
def create_task(payload: TaskInput, owner_id: str = Depends(require_user)) -> Task:
    task = Task(
        id=str(uuid4()),
        url=payload.url,
        status="awaiting_integration",
        created_at=datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z"),
    )
    with closing(_connect()) as connection, connection:
        connection.execute(
            "INSERT INTO tasks (id, owner_id, url, status, created_at) VALUES (?, ?, ?, ?, ?)",
            (task.id, owner_id, task.url, task.status, task.created_at),
        )
    return task


@router.delete("/{task_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_task(task_id: str, owner_id: str = Depends(require_user)) -> Response:
    with closing(_connect()) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute("SELECT status,note_id FROM tasks WHERE id=? AND owner_id=?", (task_id, owner_id)).fetchone()
        if row and row["status"] in (*ACTIVE, "queued"):
            raise HTTPException(status_code=409, detail="请先停止正在处理的任务。")
        if row and row["status"] == "completed" and row["note_id"]:
            # A pre-upgrade client may delete a task before opening the library.
            # Backfill generation metadata while the task and its usage still exist.
            note_versions.ensure(connection)
        cursor = connection.execute("DELETE FROM tasks WHERE id = ? AND owner_id = ?", (task_id, owner_id))
        if cursor.rowcount == 0:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Task not found")
    return Response(status_code=status.HTTP_204_NO_CONTENT)
