"""Persistent, account-scoped Bilibili video submissions.

Creating a task only records a URL. No video is fetched or processed yet.
"""

from contextlib import closing
from datetime import datetime, timezone
import re
import sqlite3
from typing import Literal
from urllib.parse import urlsplit
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, Field, field_validator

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
        # Exact netloc matching excludes credentials, explicit ports and hosts
        # such as bilibili.com.attacker.example.
        if parsed.scheme.lower() not in {"http", "https"} or parsed.netloc.lower() not in _HOSTS or not _VIDEO_PATH.fullmatch(parsed.path):
            raise ValueError("Invalid Bilibili video URL")
        return value


class Task(TaskInput):
    id: str
    status: Literal["awaiting_integration"]
    created_at: str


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
    except Exception:
        connection.close()
        raise
    return connection


@router.get("", response_model=list[Task])
def list_tasks(owner_id: str = Depends(require_user)) -> list[Task]:
    with closing(_connect()) as connection:
        rows = connection.execute(
            "SELECT id, url, status, created_at FROM tasks WHERE owner_id = ? ORDER BY created_at DESC, id DESC",
            (owner_id,),
        ).fetchall()
        return [Task(**dict(row)) for row in rows]


@router.post("", response_model=Task, status_code=status.HTTP_201_CREATED)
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
        cursor = connection.execute("DELETE FROM tasks WHERE id = ? AND owner_id = ?", (task_id, owner_id))
        if cursor.rowcount == 0:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Task not found")
    return Response(status_code=status.HTTP_204_NO_CONTENT)
