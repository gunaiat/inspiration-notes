"""Account-private study cards. The server owns the FSRS clock, state and rating history."""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, time, timedelta, timezone
import sqlite3
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response
from fsrs import Card, Rating, Scheduler, State
from pydantic import Field, ValidationError, field_validator
from starlette.concurrency import run_in_threadpool

from app import courses
from app.local_access import PrivateInputRoute, require_local_request
from app.study_generation import StudyRequest, generate_items

router = APIRouter(
    prefix="/api/flashcards", tags=["flashcards"], dependencies=[Depends(require_local_request)],
    route_class=PrivateInputRoute,
)
# Use the same deterministic scheduler for the four previews and the actual review.
_scheduler = Scheduler(desired_retention=0.9, enable_fuzzing=False)
_PROMPT = """请把核心知识整理成可独立复习的中文记忆卡片。每张卡除 source 外只有两个纯文本字段：
front 为问题（最多 500 字），back 为简明、准确的答案和必要解释（最多 2400 字）。
一张卡只考一个知识点，不同卡片的问题不能重复。提问必须具体，正面不要透露答案。
不使用 Markdown 格式，不添加无依据的内容。"""
_COLUMNS = """SELECT c.*, n.title AS note_title FROM flashcards c
              LEFT JOIN notes n ON n.id=c.note_id AND n.owner_id=c.owner_id WHERE c.owner_id=?"""


class Faces(courses.Input):
    front: str = Field(min_length=1, max_length=500)
    back: str = Field(min_length=1, max_length=2400)

    @field_validator("front", "back")
    @classmethod
    def printable(cls, value: str) -> str:
        if "\x00" in value:
            raise ValueError("Invalid text")
        value.encode("utf-8")
        return value


class Create(Faces):
    note_id: str | None = Field(default=None, min_length=1, max_length=64)


class Update(Faces):
    revision: int = Field(ge=0)


class Review(courses.Input):
    revision: int = Field(ge=0)
    rating: int = Field(ge=1, le=4)


class Search(courses.Input):
    query: str = Field(default="", max_length=100)
    stage: Literal["all", "due", "new", "learning", "review", "mastered"] = "all"
    page: int = Field(default=1, ge=1, le=1_000_000)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _stamp(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat(timespec="microseconds")


def _stage(card: Card) -> str:
    if not card.last_review:
        return "new"
    if card.state != State.Review:
        return "learning"
    return "mastered" if (card.stability or 0) >= 21 else "review"


@contextmanager
def _database(*, write: bool = False) -> Iterator[sqlite3.Connection]:
    with courses.database(write=write) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS flashcards(
            id TEXT PRIMARY KEY, owner_id TEXT NOT NULL REFERENCES auth_users(id) ON DELETE CASCADE,
            note_id TEXT REFERENCES notes(id) ON DELETE CASCADE, model TEXT,
            front TEXT NOT NULL, back TEXT NOT NULL, created_at TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 0,
            schedule TEXT NOT NULL, due TEXT NOT NULL, stage TEXT NOT NULL, reviews INTEGER NOT NULL DEFAULT 0
        )""")
        db.execute("CREATE INDEX IF NOT EXISTS cards_due ON flashcards(owner_id, due)")
        db.execute("CREATE INDEX IF NOT EXISTS cards_note ON flashcards(note_id)")
        db.execute("""CREATE TABLE IF NOT EXISTS flashcard_reviews(
            card_id TEXT NOT NULL REFERENCES flashcards(id) ON DELETE CASCADE,
            revision INTEGER NOT NULL, rated_at TEXT NOT NULL, rating INTEGER NOT NULL, PRIMARY KEY(card_id, revision)
        )""")
        db.execute("CREATE INDEX IF NOT EXISTS reviews_date ON flashcard_reviews(rated_at)")
        yield db


def _owned(db: sqlite3.Connection, owner: str, card_id: str, revision: int | None = None) -> sqlite3.Row:
    row = db.execute(_COLUMNS + " AND c.id=?", (owner, card_id)).fetchone()
    if not row:
        raise HTTPException(404, "卡片不存在或已被删除。")
    if revision is not None and row["revision"] != revision:
        raise HTTPException(409, "这张卡片已被修改或复习，请刷新后重试。")
    return row


def _display(row: sqlite3.Row) -> dict:
    return {name: row[name] for name in (
        "id", "front", "back", "note_id", "note_title", "model", "due", "stage", "reviews", "revision",
    )}


def _insert(db: sqlite3.Connection, owner: str, faces: Faces, note_id: str | None, model: str | None) -> dict:
    identifier = uuid4()
    state = Card(card_id=identifier.int, due=_now())
    now = _stamp(state.due)
    db.execute(
        """INSERT INTO flashcards(id,owner_id,note_id,model,front,back,created_at,schedule,due,stage)
           VALUES(?,?,?,?,?,?,?,?,?,?)""",
        (str(identifier), owner, note_id, model, faces.front, faces.back, now, state.to_json(), now, _stage(state)),
    )
    return _display(_owned(db, owner, str(identifier)))


@router.post("", status_code=201)
def create(payload: Create, owner: courses.Owner) -> dict:
    with _database(write=True) as db:
        if payload.note_id and not db.execute("SELECT 1 FROM notes WHERE owner_id=? AND id=?",
                                              (owner, payload.note_id)).fetchone():
            raise HTTPException(404, "关联笔记不存在，请重新选择。")
        return _insert(db, owner, payload, payload.note_id, None)


@router.post("/generate", status_code=201)
async def generate(payload: StudyRequest, owner: courses.Owner, x_expected_model_version: int = Header(ge=0)) -> list[dict]:
    generated = await generate_items(owner, payload, x_expected_model_version, _PROMPT)
    try:
        items = [(note_id, Faces.model_validate(raw)) for note_id, raw in generated.items]
    except ValidationError:
        raise HTTPException(502, "模型返回的卡片格式有误，未保存本次卡片。") from None
    if len({" ".join(faces.front.split()).casefold() for _, faces in items}) != payload.count:
        raise HTTPException(502, "模型返回的卡片问题重复或数量不符，未保存本次卡片。")

    def save() -> list[dict]:
        with _database(write=True) as db:
            generated.verify(db)
            return [_insert(db, owner, faces, note_id, generated.model) for note_id, faces in items]

    return await run_in_threadpool(save)


def _stats(db: sqlite3.Connection, owner: str, now: datetime) -> dict:
    # Calendar boundaries use the local server's timezone. Never assume a day lasts 24 hours.
    today = now.astimezone().date()
    tomorrow = datetime.combine(today + timedelta(days=1), time.min)
    stats = dict(db.execute(
        """SELECT count(*) AS total, count(*) FILTER(WHERE due<=?) AS ready,
                  count(*) FILTER(WHERE due<?) AS due_today, min(due) AS next_due,
                  count(*) FILTER(WHERE stage='mastered') AS mastered
           FROM flashcards WHERE owner_id=?""", (_stamp(now), _stamp(tomorrow), owner),
    ).fetchone())
    week = {str(today - timedelta(days=i)): 0 for i in reversed(range(7))}
    start = datetime.combine(today - timedelta(days=6), time.min)
    for row in db.execute(
        """SELECT r.rated_at FROM flashcard_reviews r JOIN flashcards c ON c.id=r.card_id
           WHERE c.owner_id=? AND r.rated_at>=? AND r.rated_at<?""", (owner, _stamp(start), _stamp(tomorrow)),
    ):
        day = datetime.fromisoformat(row["rated_at"]).astimezone().date()
        week[str(day)] += 1
    return {**stats, "week": [{"date": key, "reviews": value} for key, value in week.items()]}


@router.post("/search")
def search(payload: Search, owner: courses.Owner) -> dict:
    now = _now()
    sql, params = _COLUMNS, [owner]
    if payload.query:
        sql += " AND (instr(lower(c.front),lower(?)) OR instr(lower(c.back),lower(?)) OR instr(lower(n.title),lower(?)))"
        params.extend([payload.query] * 3)
    if payload.stage == "due":
        sql += " AND c.due<=?"
        params.append(_stamp(now))
    elif payload.stage != "all":
        sql += " AND c.stage=?"
        params.append(payload.stage)
    with _database() as db:
        size = 20
        total = db.execute(f"SELECT count(*) FROM ({sql})", params).fetchone()[0]
        page = min(payload.page, max(1, (total + size - 1) // size))
        rows = db.execute(sql + " ORDER BY c.created_at DESC,c.id LIMIT ? OFFSET ?",
                          (*params, size, (page - 1) * size))
        return {"stats": _stats(db, owner, now), "cards": [_display(row) for row in rows],
                "matched": total, "page": page, "page_size": size}


@router.get("")
def dashboard(owner: courses.Owner) -> dict:
    return search(Search(), owner)


@router.get("/next")
def next_card(owner: courses.Owner) -> dict | None:
    now = _now()
    with _database() as db:
        row = db.execute(_COLUMNS + " AND c.due<=? ORDER BY c.due,c.id LIMIT 1", (owner, _stamp(now))).fetchone()
        if not row:
            return None
        state = Card.from_json(row["schedule"])
        intervals = [int((_scheduler.review_card(state, grade, now)[0].due - now).total_seconds())
                     for grade in Rating]
        return {"card": _display(row), "intervals": intervals}


@router.post("/{card_id}/review")
def review(card_id: str, payload: Review, owner: courses.Owner) -> dict:
    with _database(write=True) as db:
        row = _owned(db, owner, card_id, payload.revision)
        state = Card.from_json(row["schedule"])
        now = _now()
        if state.due > now:
            raise HTTPException(409, "这张卡片还没到复习时间。")
        updated, _ = _scheduler.review_card(state, Rating(payload.rating), now)
        db.execute(
            """UPDATE flashcards SET schedule=?, due=?, stage=?, reviews=reviews+1, revision=revision+1
               WHERE id=? AND owner_id=?""",
            (updated.to_json(), _stamp(updated.due), _stage(updated), card_id, owner),
        )
        db.execute("INSERT INTO flashcard_reviews(card_id,revision,rated_at,rating) VALUES(?,?,?,?)",
                   (card_id, payload.revision + 1, _stamp(now), payload.rating))
        return _display(_owned(db, owner, card_id))


@router.put("/{card_id}")
def update(card_id: str, payload: Update, owner: courses.Owner) -> dict:
    with _database(write=True) as db:
        _owned(db, owner, card_id, payload.revision)
        db.execute("UPDATE flashcards SET front=?,back=?,revision=revision+1 WHERE id=? AND owner_id=?",
                   (payload.front, payload.back, card_id, owner))
        return _display(_owned(db, owner, card_id))


@router.delete("/{card_id}", status_code=204)
def delete(card_id: str, owner: courses.Owner, revision: int = Query(ge=0)) -> Response:
    with _database(write=True) as db:
        _owned(db, owner, card_id, revision)
        db.execute("DELETE FROM flashcards WHERE id=? AND owner_id=?", (card_id, owner))
        return Response(status_code=204)
