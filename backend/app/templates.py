"""Account-scoped, user-defined Markdown note templates."""

from collections.abc import Iterator
from contextlib import closing, contextmanager
import sqlite3
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel, Field, field_validator

from app import timestamps
from app.auth import require_user
from app.database import connect
from app.local_access import require_local_request

router = APIRouter(prefix="/api/templates", tags=["templates"], dependencies=[Depends(require_local_request)])


class TemplateInput(BaseModel):
    name: str = Field(min_length=1, max_length=60, strict=True)
    content: str = Field(max_length=20_000, strict=True)

    @field_validator("name", mode="before")
    @classmethod
    def trim_name(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value

    @field_validator("content")
    @classmethod
    def validate_content(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Template content cannot be blank")
        if value.count("{{content}}") > 1:
            raise ValueError("Use at most one {{content}} placeholder")
        return value


class TemplateUpdate(TemplateInput):
    expected_updated_at: str = Field(min_length=1, max_length=64, strict=True)


class Template(TemplateInput):
    id: str
    created_at: str
    updated_at: str


@contextmanager
def _database() -> Iterator[sqlite3.Connection]:
    with closing(connect()) as db, db:
        db.execute(
            """CREATE TABLE IF NOT EXISTS templates (
                id TEXT PRIMARY KEY,
                owner_id TEXT NOT NULL REFERENCES auth_users(id) ON DELETE CASCADE,
                name TEXT NOT NULL,
                content TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )"""
        )
        db.execute("CREATE INDEX IF NOT EXISTS templates_owner_updated ON templates(owner_id, updated_at DESC, id DESC)")
        yield db


def _check_version(db: sqlite3.Connection, template_id: str, owner_id: str, expected: str) -> str:
    # Hold the write lock from the version check through the caller's update or delete.
    db.execute("BEGIN IMMEDIATE")
    row = db.execute(
        "SELECT created_at, updated_at FROM templates WHERE id = ? AND owner_id = ?", (template_id, owner_id)
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Template not found")
    if row["updated_at"] != expected:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Template has changed since it was loaded")
    return row["created_at"]


@router.get("", response_model=list[Template])
def list_templates(owner_id: str = Depends(require_user)) -> list[Template]:
    with _database() as db:
        rows = db.execute(
            "SELECT id, name, content, created_at, updated_at FROM templates WHERE owner_id = ? "
            "ORDER BY updated_at DESC, id DESC", (owner_id,)
        )
        return [Template(**dict(row)) for row in rows]


@router.post("", response_model=Template, status_code=status.HTTP_201_CREATED)
def create_template(payload: TemplateInput, owner_id: str = Depends(require_user)) -> Template:
    timestamp = timestamps.now()
    template_id = str(uuid4())
    with _database() as db:
        db.execute(
            "INSERT INTO templates (id, owner_id, name, content, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
            (template_id, owner_id, payload.name, payload.content, timestamp, timestamp),
        )
    return Template(id=template_id, name=payload.name, content=payload.content, created_at=timestamp, updated_at=timestamp)


@router.put("/{template_id}", response_model=Template)
def update_template(template_id: str, payload: TemplateUpdate, owner_id: str = Depends(require_user)) -> Template:
    with _database() as db:
        created_at = _check_version(db, template_id, owner_id, payload.expected_updated_at)
        updated_at = timestamps.next_timestamp(payload.expected_updated_at)
        db.execute(
            "UPDATE templates SET name = ?, content = ?, updated_at = ? WHERE id = ? AND owner_id = ?",
            (payload.name, payload.content, updated_at, template_id, owner_id),
        )
    return Template(id=template_id, name=payload.name, content=payload.content, created_at=created_at, updated_at=updated_at)


@router.delete("/{template_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_template(
    template_id: str,
    expected_updated_at: str = Query(min_length=1, max_length=64),
    owner_id: str = Depends(require_user),
) -> Response:
    with _database() as db:
        _check_version(db, template_id, owner_id, expected_updated_at)
        db.execute("DELETE FROM templates WHERE id = ? AND owner_id = ?", (template_id, owner_id))
    return Response(status_code=status.HTTP_204_NO_CONTENT)
