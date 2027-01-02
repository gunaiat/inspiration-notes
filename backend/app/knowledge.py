"""Search the signed-in user's library and retain separately scoped conversations."""

from contextlib import closing
import json
import sqlite3
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field, model_validator

from app import ai_usage, bailian, knowledge_index, knowledge_vectors, note_chat, note_sources, notes
from app import organization, timestamps, user_models
from app.auth import require_user
from app.local_access import PrivateInputRoute, require_local_request

router = APIRouter(
    prefix="/api/knowledge", tags=["knowledge"], dependencies=[Depends(require_local_request)],
    route_class=PrivateInputRoute,
)


def _account(x_expected_account: str = Header(), owner: str = Depends(require_user)) -> str:
    return owner


Owner = Annotated[str, Depends(_account)]
Identifier = Annotated[str, Field(min_length=1, max_length=64)]


class Query(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    question: str = Field(min_length=1, max_length=2000, repr=False)
    folder_id: Identifier | None = None
    note_ids: list[Identifier] = Field(default_factory=list, min_length=1, max_length=100)

    @model_validator(mode="after")
    def check_scope(self):
        if self.folder_id and self.note_ids:
            raise ValueError("Choose either notes or a folder")
        if len(set(self.note_ids)) != len(self.note_ids):
            raise ValueError("Select each note only once")
        return self


class Question(Query):
    session_id: Identifier | None = None


class Session(BaseModel):
    id: str
    title: str
    folder_id: str | None
    note_ids: list[str]
    updated_at: str


def _ensure(db: sqlite3.Connection) -> None:
    db.execute(
        """CREATE TABLE IF NOT EXISTS knowledge_sessions (
            id TEXT PRIMARY KEY,
            owner_id TEXT NOT NULL REFERENCES auth_users(id) ON DELETE CASCADE,
            title TEXT NOT NULL, folder_id TEXT, note_ids TEXT NOT NULL, updated_at TEXT NOT NULL
        )"""
    )
    db.execute("CREATE INDEX IF NOT EXISTS knowledge_owner ON knowledge_sessions(owner_id, updated_at)")
    db.execute(
        """CREATE TABLE IF NOT EXISTS knowledge_turns (
            seq INTEGER PRIMARY KEY, session_id TEXT NOT NULL REFERENCES knowledge_sessions(id) ON DELETE CASCADE,
            turn TEXT NOT NULL
        )"""
    )
    db.execute("CREATE INDEX IF NOT EXISTS knowledge_history ON knowledge_turns(session_id, seq)")
    # Track every document included in the provider context, even when the answer omits its citation.
    db.execute(
        """CREATE TABLE IF NOT EXISTS knowledge_dependencies (
            session_id TEXT NOT NULL REFERENCES knowledge_sessions(id) ON DELETE CASCADE,
            note_id TEXT NOT NULL REFERENCES notes(id) ON DELETE CASCADE,
            revision TEXT NOT NULL, PRIMARY KEY(session_id, note_id)
        )"""
    )
    db.execute("CREATE INDEX IF NOT EXISTS knowledge_note ON knowledge_dependencies(note_id)")
    db.execute(
        """CREATE TRIGGER IF NOT EXISTS knowledge_note_delete BEFORE DELETE ON notes BEGIN
            DELETE FROM knowledge_sessions WHERE id IN (
                SELECT session_id FROM knowledge_dependencies WHERE note_id=old.id
            );
        END"""
    )


def _session(row: sqlite3.Row) -> Session:
    return Session(id=row["id"], title=row["title"], folder_id=row["folder_id"],
                   note_ids=json.loads(row["note_ids"]), updated_at=row["updated_at"])


def _load(db: sqlite3.Connection, owner: str, sid: str) -> Session:
    row = db.execute("SELECT * FROM knowledge_sessions WHERE id=? AND owner_id=?", (sid, owner)).fetchone()
    if not row:
        raise HTTPException(404, "Session not found")
    return _session(row)


@router.get("/catalog")
def catalog(owner: Owner) -> list[dict]:
    with closing(notes._connect()) as db:
        return [dict(row) for row in db.execute(
            "SELECT id, title FROM notes WHERE owner_id=? ORDER BY updated_at DESC, id DESC", (owner,),
        )]


def _index_status(owner: str, *, retry: bool) -> dict:
    with closing(notes._connect()) as db:
        ids = [row[0] for row in db.execute("SELECT id FROM notes WHERE owner_id=?", (owner,))]
    knowledge_index.prepare(owner, ids)
    return knowledge_vectors.progress(owner, retry=retry)


@router.get("/index")
def index_status(owner: Owner) -> dict:
    return _index_status(owner, retry=False)


@router.post("/index/retry")
def retry_index(owner: Owner) -> dict:
    return _index_status(owner, retry=True)


@router.get("/sessions")
def sessions(owner: Owner) -> list[Session]:
    with closing(notes._connect()) as db, db:
        _ensure(db)
        return [_session(row) for row in db.execute(
            "SELECT * FROM knowledge_sessions WHERE owner_id=? ORDER BY updated_at DESC, id DESC", (owner,),
        )]


class Turn(BaseModel):
    id: str
    question: str
    answer: str
    model: str
    created_at: str
    citations: list[knowledge_index.Passage]
    mode: Literal["keyword", "hybrid"] = "keyword"
    message: str = ""


def _history(db: sqlite3.Connection, sid: str, limit: int) -> list[Turn]:
    rows = db.execute(
        "SELECT turn FROM knowledge_turns WHERE session_id=? ORDER BY seq DESC LIMIT ?", (sid, limit),
    ).fetchall()
    return [Turn.model_validate_json(row["turn"]) for row in reversed(rows)]


@router.get("/sessions/{sid}")
def history(sid: str, owner: Owner) -> list[Turn]:
    with closing(notes._connect()) as db, db:
        _ensure(db)
        _load(db, owner, sid)
        return _history(db, sid, note_chat._HISTORY_LIMIT)


@router.delete("/sessions/{sid}", status_code=204)
def clear(sid: str, owner: Owner) -> Response:
    key = (owner, "knowledge:" + sid)
    note_chat._reserve(key)
    try:
        with closing(notes._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            _ensure(db)
            _load(db, owner, sid)
            db.execute("DELETE FROM knowledge_sessions WHERE owner_id=? AND id=?", (owner, sid))
        return Response(status_code=204)
    finally:
        note_chat._release(key)


def _scope(db: sqlite3.Connection, owner: str, query: Query) -> dict[str, str]:
    selected = None
    if query.folder_id:
        selected = set(organization.folder_note_ids(db, owner, query.folder_id))
    elif query.note_ids:
        selected = set(query.note_ids)
    rows = db.execute(
        """SELECT n.id, n.updated_at, coalesce(s.version, -1) AS version FROM notes n
           LEFT JOIN note_sources s ON s.note_id=n.id AND s.owner_id=n.owner_id
           WHERE n.owner_id=? ORDER BY n.updated_at DESC, n.id DESC""", (owner,),
    )
    scope = {row["id"]: f"{row['updated_at']}:{row['version']}" for row in rows
             if selected is None or row["id"] in selected}
    if selected is not None and len(scope) != len(selected):
        raise HTTPException(404, "Note not found")
    return scope


def _check_scope(revisions: dict[str, str], scope: dict[str, str]) -> None:
    if not revisions.items() <= scope.items():
        raise HTTPException(409, "Scope changed")


def _prepare(owner: str, query: Query) -> dict[str, str]:
    with closing(notes._connect()) as db, db:
        note_sources._ensure_table(db)
        _ensure(db)
        scope = _scope(db, owner, query)
    if scope:
        knowledge_index.prepare(owner, list(scope))
    return scope


@router.post("/search")
def search(query: Query, owner: Owner) -> dict:
    scope = _prepare(owner, query)
    if not scope:
        return {"total_notes": 0, "results": []}
    with closing(notes._connect()) as db, db:
        db.execute("BEGIN")
        _check_scope(scope, _scope(db, owner, query))
        passages, message = knowledge_index.find(db, owner, list(scope), query.question, sample=False)
        return {"total_notes": len(scope), "results": passages,
                "mode": "keyword" if message else "hybrid", "message": message}


def _answer_context(
    owner: str, payload: Question, scope: dict[str, str],
) -> tuple[dict, list[knowledge_index.Passage], dict[str, str], str]:
    with closing(notes._connect()) as db, db:
        db.execute("BEGIN")
        previous = []
        dependencies = {}
        if payload.session_id:
            session = _load(db, owner, payload.session_id)
            if session.folder_id != payload.folder_id or set(session.note_ids) != set(payload.note_ids):
                raise HTTPException(409, "Scope changed")
            dependencies = dict(db.execute(
                "SELECT note_id, revision FROM knowledge_dependencies WHERE session_id=?", (session.id,),
            ))
            _check_scope(dependencies, scope)
            previous = _history(db, session.id, note_chat._CONTEXT_TURNS)
        if not scope:
            raise HTTPException(422, "所选范围内还没有笔记，请先添加笔记或切换范围。")
        _check_scope(scope, _scope(db, owner, payload))
        query = payload.question
        if previous and len(query) < 40:
            query += " " + " ".join(turn.question for turn in reversed(previous))
        # A comparison of two named topics should not pull unrelated documents into context.
        # Use representative samples for explicitly selected collections or broad overviews.
        overview = bool(payload.note_ids) or any(word in query for word in (
            "所有笔记", "全部笔记", "这几篇", "这些笔记", "不同笔记", "各篇", "每篇", "根据笔记中的重要概念",
        ))
        general = any(word in query for word in (
            "总结", "概括", "概览", "对比", "比较", "核心", "整理", "归纳", "自测", "共识",
            "出题", "测验", "回顾", "复习", "梳理", "提炼", "重点", "要点", "共同点", "异同", "不同点",
        ))
        passages, message = knowledge_index.find(db, owner, list(scope), query, sample=overview, fallback=general)
        if not passages:
            raise HTTPException(422, "没有检索到相关内容。请更换关键词或调整查阅范围，本次未扣额度。")
    for note_id in payload.note_ids:
        dependencies[note_id] = scope[note_id]
    for passage in passages:
        dependencies[passage.note_id] = scope[passage.note_id]
    previous_turns = [{
        "question": turn.question[:600],
        "answer": note_chat._REFERENCE.sub(lambda m: m["code"] or "", turn.answer)[:1200],
    } for turn in previous]
    context = {
        "library": True, "title": "知识库", "question": payload.question, "selection": "",
        "history": previous_turns, "passages": [p.model_dump(exclude={"note_id", "match"}) for p in passages],
    }
    return context, passages, dependencies, message


def _save(
    owner: str, question: Question, dependencies: dict[str, str], turn: Turn,
) -> dict:
    with closing(notes._connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        try:
            _check_scope(dependencies, _scope(db, owner, question))
            if question.session_id:
                _load(db, owner, question.session_id)
        except HTTPException:
            raise bailian.GenerationError("来源或对话已变化，本轮回答未保存。请刷新后重试。") from None
        if not db.execute("SELECT 1 FROM auth_users WHERE id=? AND is_active=1", (owner,)).fetchone():
            raise bailian.GenerationError("当前账号不可用，本轮回答未保存。")
        sid = question.session_id or str(uuid4())
        if question.session_id:
            db.execute("UPDATE knowledge_sessions SET updated_at=? WHERE id=?", (turn.created_at, sid))
        else:
            db.execute(
                "INSERT INTO knowledge_sessions (id, owner_id, title, folder_id, note_ids, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (sid, owner, turn.question[:80], question.folder_id, json.dumps(question.note_ids), turn.created_at),
            )
        db.executemany(
            "INSERT OR IGNORE INTO knowledge_dependencies VALUES (?, ?, ?)",
            ((sid, note_id, version) for note_id, version in dependencies.items()),
        )
        db.execute("INSERT INTO knowledge_turns (session_id, turn) VALUES (?, ?)", (sid, turn.model_dump_json()))
        db.execute(
            """DELETE FROM knowledge_turns WHERE seq IN (
                SELECT seq FROM knowledge_turns WHERE session_id=? ORDER BY seq DESC LIMIT -1 OFFSET ?
            )""", (sid, note_chat._HISTORY_LIMIT),
        )
        return {"turn": turn.model_dump(), "session": _load(db, owner, sid).model_dump()}


@router.post("/ask", response_class=note_chat._ChatStream, status_code=200)
def ask(payload: Question, owner: Owner, x_expected_model_version: int = Header(ge=0)) -> Response:
    key = (owner, "knowledge:" + (payload.session_id or ""))
    note_chat._reserve(key)
    try:
        context, passages, dependencies, message = _answer_context(owner, payload, _prepare(owner, payload))
        config = user_models.configuration(owner, expected_version=x_expected_model_version)
        if not config.api_key:
            raise HTTPException(503, "请先在模型设置中配置生成模型。")
        # Revalidate the exact context under the same lock as quota reservation. No network I/O in a transaction.
        with closing(notes._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if payload.session_id:
                _load(db, owner, payload.session_id)
            _check_scope(dependencies, _scope(db, owner, payload))
            ai_usage.start_call_in(db, owner)

        def save(answer: str, references: list[int]) -> dict:
            turn = Turn(
                id=str(uuid4()), question=payload.question, model=config.model, created_at=timestamps.now(),
                answer=answer, citations=[passages[i - 1] for i in references],
                mode="keyword" if message else "hybrid", message=message,
            )
            return _save(owner, payload, dependencies, turn)

        return note_chat._ChatStream(key, note_chat.stream_answer(owner, context, config, save))
    except BaseException:
        note_chat._release(key)
        raise
