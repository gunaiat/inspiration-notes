"""Grounded per-note Q&A using the authenticated account's current text model."""

from collections.abc import AsyncIterator, Callable
from contextlib import aclosing, closing
import re
import sqlite3
from threading import Lock
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool
from starlette.types import Receive, Scope, Send

from app import ai, ai_usage, bailian, note_sources, notes, timestamps, user_models
from app.auth import require_user
from app.local_access import PrivateInputRoute, require_local_request

router = APIRouter(
    prefix="/api/notes", tags=["chat"], dependencies=[Depends(require_local_request)], route_class=PrivateInputRoute
)

_HISTORY_LIMIT = 50
_CONTEXT_TURNS = 6
_CUE = re.compile(r"^\[(\d\d):([0-5]\d):([0-5]\d)\][ \t]*", re.M)
# Code, Markdown links and image labels are not citations.
_REFERENCE = re.compile(
    r"(?P<code>```.*?```|~~~.*?~~~|`[^`\n]*`)|(?<![!\\])\[(?P<id>[1-9][0-9]?)\](?!\()",
    re.S,
)
_TERMS = re.compile(r"[a-z0-9_]+|[\u3400-\u9fff]+")


class Question(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    question: str = Field(min_length=1, max_length=2000, repr=False)
    selection: str = Field(default="", max_length=4000, repr=False)
    expected_updated_at: str = Field(min_length=1, max_length=64)
    expected_source_version: int | None = Field(default=None, ge=0)


class Citation(BaseModel):
    id: int
    kind: Literal["note", "transcript"]
    text: str
    seconds: int | None = None


class Turn(BaseModel):
    id: str
    question: str
    selection: str
    answer: str
    model: str
    created_at: str
    citations: list[Citation]


def _ensure(db: sqlite3.Connection) -> None:
    db.execute(
        """CREATE TABLE IF NOT EXISTS note_chat (
            seq INTEGER PRIMARY KEY,
            note_id TEXT NOT NULL REFERENCES notes(id) ON DELETE CASCADE,
            owner_id TEXT NOT NULL REFERENCES auth_users(id) ON DELETE CASCADE,
            turn TEXT NOT NULL
        )"""
    )
    db.execute("CREATE INDEX IF NOT EXISTS note_chat_history ON note_chat(note_id, owner_id, seq)")


def _history(db: sqlite3.Connection, note_id: str, owner: str, limit: int) -> list[Turn]:
    _ensure(db)
    rows = db.execute(
        "SELECT turn FROM note_chat WHERE note_id=? AND owner_id=? ORDER BY seq DESC LIMIT ?",
        (note_id, owner, limit),
    ).fetchall()
    return [Turn.model_validate_json(row["turn"]) for row in reversed(rows)]


@router.get("/{note_id}/chat")
def history(note_id: str, x_expected_account: str = Header(), owner: str = Depends(require_user)) -> list[Turn]:
    with closing(notes._connect()) as db, db:
        notes._get_note(db, note_id, owner)
        return _history(db, note_id, owner, _HISTORY_LIMIT)


# The application runs in one process. Reserve a note for an entire response, including
# preflight and ASGI disconnects, without holding a database transaction over a network call.
_lock = Lock()
_active: set[tuple[str, str]] = set()


def _reserve(key: tuple[str, str]) -> None:
    with _lock:
        if key in _active:
            raise HTTPException(409, "Chat in progress")
        _active.add(key)


def _release(key: tuple[str, str]) -> None:
    with _lock:
        _active.discard(key)


@router.delete("/{note_id}/chat", status_code=204)
def clear_history(note_id: str, x_expected_account: str = Header(), owner: str = Depends(require_user)) -> Response:
    key = (owner, note_id)
    _reserve(key)
    try:
        with closing(notes._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            notes._get_note(db, note_id, owner)
            _ensure(db)
            db.execute("DELETE FROM note_chat WHERE note_id=? AND owner_id=?", (note_id, owner))
        return Response(status_code=204)
    finally:
        _release(key)


def _terms(text: str) -> set[str]:
    """Match identifiers as words and Chinese text as overlapping pairs."""
    result = set()
    for word in _TERMS.findall(text.lower()):
        if word.isascii() or len(word) == 1:
            result.add(word)
        else:
            result.update(word[i:i + 2] for i in range(len(word) - 1))
    return result


def _chunks(text: str, transcript: bool) -> list[tuple[str, int | None]]:
    """Preserve actual cue times even when a user has corrected a caption."""
    chunks = []
    markers = list(_CUE.finditer(text)) if transcript else []
    start, seconds = 0, None
    for marker in [*markers, None]:
        end = marker.start() if marker else len(text)
        while start < end:
            cut = min(start + 500, end)
            if cut < end:
                # Prefer a paragraph boundary within the latter half of each passage.
                split = text.rfind("\n", start + 250, cut)
                if split != -1:
                    cut = split + 1
            chunk = text[start:cut].strip()
            if chunk:
                chunks.append((chunk, seconds))
            # A hard split can bisect a term. Keep a small overlap in unbroken paragraphs.
            start = cut - 32 if cut < end and not text[cut - 1].isspace() else cut
        if marker:
            hours, minutes, secs = map(int, marker.groups())
            start = marker.end()
            seconds = hours * 3600 + minutes * 60 + secs
    return chunks


def _select(chunks: list[tuple[str, int | None]], terms: set[str], limit: int) -> list[tuple[str, int | None]]:
    if len(chunks) <= limit:
        return chunks
    # Keep relevant passages and sample the rest across the full document for broad questions.
    scores = [len(terms & _terms(text)) for text, _ in chunks]
    ranked = sorted((i for i, score in enumerate(scores) if score), key=scores.__getitem__, reverse=True)
    selected = set(ranked[:limit // 2])
    # Include nearby lines when interpreting terse or sentence-level subtitles.
    for index in ranked[:limit // 2]:
        for neighbor in (index - 1, index + 1):
            if 0 <= neighbor < len(chunks) and len(selected) < limit * 3 // 4:
                selected.add(neighbor)
    rest = [i for i in range(len(chunks)) if i not in selected]
    slots = limit - len(selected)
    selected.update(rest[round(i * (len(rest) - 1) / (slots - 1))] for i in range(slots))
    return [chunks[i] for i in sorted(selected)]


def _context(note: notes.Note, transcript: str, payload: Question, previous: list[Turn]) -> dict:
    query = payload.question + " " + payload.selection
    if previous and len(query) < 20:
        query += " " + previous[-1].question
    terms = _terms(query)
    passages = []
    body = re.sub(r"\A视频来源：<https://www\.bilibili\.com/video/[^>\n]+>\s*", "", note.content)
    for kind, text, limit in (("transcript", transcript, 24), ("note", body, 16 if transcript else 30)):
        for chunk, seconds in _select(_chunks(text, kind == "transcript"), terms, limit):
            passages.append(Citation(id=len(passages) + 1, kind=kind, text=chunk, seconds=seconds).model_dump())
    if not passages:
        raise HTTPException(422, "请先补充并保存笔记正文，再发起问答。")
    history = [{
        "question": turn.question[:600], "selection": turn.selection[:400],
        "answer": _REFERENCE.sub(lambda m: m["code"] or "", turn.answer)[:1200],
    } for turn in previous]
    return dict(title=note.title, question=payload.question, selection=payload.selection, history=history, passages=passages)


def _charge(owner: str, note: notes.Note, source: note_sources.Source | None) -> None:
    # Ranking a very long document takes time. Recheck both snapshots under the quota
    # transaction so we don't pay for a note that was meanwhile changed or removed.
    with closing(notes._connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            """SELECT n.updated_at, coalesce(s.version, 0) AS source_version
               FROM notes n LEFT JOIN note_sources s ON s.note_id=n.id AND s.owner_id=n.owner_id
               WHERE n.id=? AND n.owner_id=?""",
            (note.id, owner),
        ).fetchone()
        if not row:
            raise HTTPException(404, "Note not found")
        if row["updated_at"] != note.updated_at or row["source_version"] != (source.version if source else 0):
            raise HTTPException(409, "Note changed")
        ai_usage.start_call_in(db, owner)


def _save(owner: str, note_id: str, turn: Turn) -> None:
    with closing(notes._connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        # The user may have deleted the note or an administrator disabled the account during generation.
        result = db.execute(
            """INSERT INTO note_chat (note_id, owner_id, turn)
               SELECT n.id, n.owner_id, ? FROM notes n JOIN auth_users u ON n.owner_id=u.id
               WHERE n.id=? AND n.owner_id=? AND u.is_active=1""",
            (turn.model_dump_json(), note_id, owner),
        )
        if not result.rowcount:
            raise bailian.GenerationError("笔记已删除或账号不可用，本次回答未保存。")
        db.execute(
            """DELETE FROM note_chat WHERE seq IN (
                   SELECT seq FROM note_chat WHERE note_id=? AND owner_id=? ORDER BY seq DESC LIMIT -1 OFFSET ?
               )""",
            (note_id, owner, _HISTORY_LIMIT),
        )


async def stream_answer(
    owner: str, context: dict, config: user_models.ModelConfig, save: Callable[[str, list[int]], dict],
) -> AsyncIterator[str]:
    """Stream deltas, then persist only validated answers and server-selected citation numbers."""
    try:
        stream = bailian.stream_chat(api_key=config.api_key, model=config.model, base_url=config.base_url, context=context)
        parts = []
        async with aclosing(stream):
            async for event in stream:
                if event["type"] == "delta":
                    parts.append(event["text"])
                    yield ai._line(type="delta", text=event["text"])
                elif event["type"] == "done":
                    if event["usage"] is not None:
                        await run_in_threadpool(ai_usage.record_tokens, owner, event["usage"])
                    break
                else:
                    raise bailian.GenerationError("模型返回的数据异常，请重试。")
            else:
                raise bailian.GenerationError("问答连接已中断，未保存不完整的回答。")
        answer = "".join(parts).strip()
        # Citation text and times always come from the saved source, never from provider output.
        passages = context["passages"]
        cited = {}

        def validate(match: re.Match) -> str:
            if match["code"]:
                return match[0]
            index = int(match["id"])
            if index > len(passages):
                return ""
            cited[index] = None
            return match[0]

        answer = _REFERENCE.sub(validate, answer).strip()
        if not answer:
            raise bailian.GenerationError("未收到有效的回答，请重试。")
        result = await run_in_threadpool(save, answer, list(cited))
        yield ai._line(type="done", **result)
    except bailian.GenerationError as exc:
        yield ai._line(type="error", message=str(exc))
    except Exception:
        yield ai._line(type="error", message="问答失败，请稍后重试。")


class _ChatStream(ai._NoteStream):
    def __init__(self, key: tuple[str, str], events: AsyncIterator[str]):
        self.key = key
        super().__init__(events, headers={"X-Accel-Buffering": "no"})

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            _release(self.key)


@router.post("/{note_id}/chat", response_class=_ChatStream, status_code=200)
def ask(
    note_id: str, payload: Question, x_expected_account: str = Header(),
    x_expected_model_version: int = Header(ge=0),
    owner: str = Depends(require_user),
) -> Response:
    key = (owner, note_id)
    _reserve(key)
    try:
        with closing(notes._connect()) as db, db:
            note = notes._get_note(db, note_id, owner)
            if note.updated_at != payload.expected_updated_at:
                raise HTTPException(409, "Note changed")
            previous = _history(db, note_id, owner, _CONTEXT_TURNS)
        config = user_models.configuration(owner, expected_version=x_expected_model_version)
        if not config.api_key:
            raise HTTPException(503, "请先在模型设置中配置生成模型。")
        source = note_sources.get(owner, note_id)
        if payload.expected_source_version is not None and payload.expected_source_version != (source.version if source else 0):
            raise HTTPException(409, "Note changed")
        context = _context(note, source.transcript if source else "", payload, previous)
        _charge(owner, note, source)

        def save(answer: str, references: list[int]) -> dict:
            turn = Turn(
                id=str(uuid4()), question=payload.question, selection=payload.selection,
                answer=answer, model=config.model, created_at=timestamps.now(),
                citations=[Citation(**context["passages"][i - 1]) for i in references],
            )
            _save(owner, note_id, turn)
            return {"turn": turn.model_dump()}

        return _ChatStream(key, stream_answer(owner, context, config, save))
    except BaseException:
        _release(key)
        raise
