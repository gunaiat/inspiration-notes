"""Account-private practice papers. All grading and retries run locally."""

from contextlib import closing, contextmanager
import json
import re
import sqlite3
from typing import Annotated, Literal
import unicodedata
from uuid import uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response
from pydantic import Field, ValidationError, model_validator
from starlette.concurrency import run_in_threadpool

from app import courses, notes, timestamps
from app.local_access import PrivateInputRoute, require_local_request
from app.study_generation import StudyRequest, generate_items


router = APIRouter(prefix="/api/practice", tags=["practice"], dependencies=[Depends(require_local_request)],
                   route_class=PrivateInputRoute)

Kind = Literal["single", "multiple", "judge", "blank", "short"]
Difficulty = Literal["easy", "standard", "challenge"]
_LEVEL = {"easy": "基础识记", "standard": "理解与应用", "challenge": "比较与推理"}
_RULES = {
    "single": '单选题，options 是 4 个不同的选项，answer 为正确选项的字母，例如 "B"。',
    "multiple": '多选题，options 是 4 个不同的选项，至少两个正确，answer 按字母顺序拼接，例如 "AC"。',
    "judge": '判断题，answer 为 "正确" 或 "错误"。',
    "blank": '填空题，用 ____ 表示唯一空格，answer 为可从资料中找到的唯一简短填空内容。',
    "short": '简答题，answer 为参考答案，另给出 keywords 数组，含 2 到 5 个参考答案中原样出现的关键术语。',
}
_Id = Annotated[str, Field(min_length=1, max_length=64)]
_Option = Annotated[str, Field(min_length=1, max_length=500)]
_Keyword = Annotated[str, Field(min_length=1, max_length=80)]


class PaperRequest(StudyRequest):
    kinds: list[Kind] = Field(min_length=1, max_length=5)
    difficulty: Difficulty

    @model_validator(mode="after")
    def check_kinds(self):
        if len(set(self.kinds)) != len(self.kinds) or len(self.kinds) > self.count:
            raise ValueError("Select at least one question per kind")
        return self


def _normal(text: str) -> str:
    return unicodedata.normalize("NFKC", text.strip())


class Question(courses.Input):
    kind: Kind
    question: str = Field(min_length=1, max_length=1600)
    options: list[_Option] = Field(default_factory=list, max_length=6)
    answer: str = Field(min_length=1, max_length=2000)
    explanation: str = Field(min_length=1, max_length=2000)
    keywords: list[_Keyword] = Field(default_factory=list, max_length=8)

    @model_validator(mode="after")
    def check_solution(self):
        if self.kind in ("single", "multiple"):
            self.options = [re.sub(rf"^{letter}[.、．)]\s*", "", option).strip()
                            for letter, option in zip("ABCDEF", self.options)]
            if (not all(self.options) or len(self.options) < 2
                    or len(set(map(_normal, self.options))) != len(self.options)):
                raise ValueError("Invalid choices")
            letters = re.sub(r"[,、\s]+", "", _normal(self.answer)).upper()
            if (not letters or not set(letters) <= set("ABCDEF"[:len(self.options)])
                    or len(set(letters)) != len(letters) or (len(letters) == 1) != (self.kind == "single")):
                raise ValueError("Invalid solution")
            self.answer = "".join(sorted(letters))
        elif self.options or (self.kind == "judge" and self.answer not in ("正确", "错误")):
            raise ValueError("Invalid answer")
        if self.kind == "short":
            terms = {_normal(term).casefold() for term in self.keywords}
            if (len(terms) < 2 or len(terms) != len(self.keywords)
                    or not all(word in _normal(self.answer).casefold() for word in terms)):
                raise ValueError("Invalid grading terms")
        elif self.keywords:
            raise ValueError("Unexpected grading terms")
        return self


class Answer(courses.Input):
    id: _Id
    version: int = Field(ge=0)
    answer: str = Field(max_length=3000)


class Submission(courses.Input):
    paper_id: _Id | None = None
    answers: list[Answer] = Field(min_length=1, max_length=20)


def _grade(item: Question, answer: str) -> bool:
    if not answer:
        return False
    if item.kind == "short":
        text = _normal(answer).casefold()
        hits = sum(_normal(term).casefold() in text for term in item.keywords)
        return 3 * hits >= 2 * len(item.keywords)
    if item.kind == "multiple":
        answer = "".join(sorted(answer))
    return _normal(item.answer) == _normal(answer)


@contextmanager
def _database(*, write=False):
    with closing(notes._connect()) as db, db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS practice_papers(
                id TEXT PRIMARY KEY, owner_id TEXT NOT NULL REFERENCES auth_users(id) ON DELETE CASCADE,
                created_at TEXT NOT NULL, model TEXT NOT NULL, difficulty TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS practice_owner ON practice_papers(owner_id, created_at);
            CREATE TABLE IF NOT EXISTS practice_questions(
                id TEXT PRIMARY KEY, paper_id TEXT NOT NULL REFERENCES practice_papers(id) ON DELETE CASCADE,
                note_id TEXT NOT NULL REFERENCES notes(id) ON DELETE CASCADE,
                position INTEGER NOT NULL, data TEXT NOT NULL, version INTEGER NOT NULL DEFAULT 0,
                UNIQUE(paper_id, position)
            );
            CREATE INDEX IF NOT EXISTS practice_note ON practice_questions(note_id);
            CREATE TABLE IF NOT EXISTS practice_runs(
                id TEXT PRIMARY KEY, owner_id TEXT NOT NULL REFERENCES auth_users(id) ON DELETE CASCADE,
                created_at TEXT NOT NULL, retry INTEGER NOT NULL
            );
            CREATE INDEX IF NOT EXISTS practice_run_owner ON practice_runs(owner_id, created_at);
            CREATE TABLE IF NOT EXISTS practice_answers(
                run_id TEXT NOT NULL REFERENCES practice_runs(id) ON DELETE CASCADE,
                question_id TEXT NOT NULL REFERENCES practice_questions(id) ON DELETE CASCADE,
                position INTEGER NOT NULL, version INTEGER NOT NULL, answer TEXT NOT NULL, correct INTEGER NOT NULL,
                PRIMARY KEY(run_id, question_id), UNIQUE(question_id, version)
            );
            CREATE TRIGGER IF NOT EXISTS practice_empty_paper AFTER DELETE ON practice_questions
              WHEN NOT EXISTS (SELECT 1 FROM practice_questions WHERE paper_id=OLD.paper_id)
              BEGIN DELETE FROM practice_papers WHERE id=OLD.paper_id; END;
            CREATE TRIGGER IF NOT EXISTS practice_empty_run AFTER DELETE ON practice_answers
              WHEN NOT EXISTS (SELECT 1 FROM practice_answers WHERE run_id=OLD.run_id)
              BEGIN DELETE FROM practice_runs WHERE id=OLD.run_id; END;
        """)
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        yield db


# Titles always come from the remaining owned notes. Removing one note from a
# mixed paper also removes its questions and answers from historical scores.
_JOIN = """ FROM practice_questions q
            JOIN practice_papers p ON p.id=q.paper_id
            JOIN notes n ON n.id=q.note_id AND n.owner_id=p.owner_id """
_LATEST = """ JOIN practice_answers a ON a.question_id=q.id AND a.version=q.version """
_FIELDS = "q.id, q.note_id, n.title, q.version, q.data"


def _question(row: sqlite3.Row, *, graded=False):
    data = json.loads(row["data"])
    item = dict(id=row["id"], note_id=row["note_id"], title=row["title"], version=row["version"],
                question=data["question"], options=data["options"], kind=data["kind"])
    if graded:
        item.update(run_id=row["run_id"], answer=data["answer"], explanation=data["explanation"], keywords=data["keywords"],
                    response=row["answer"], correct=bool(row["correct"]))
    return item


def _paper(db: sqlite3.Connection, owner: str, paper_id: str):
    rows = db.execute(f"SELECT {_FIELDS} {_JOIN} WHERE p.owner_id=? AND p.id=? ORDER BY q.position",
                      (owner, paper_id)).fetchall()
    if not rows:
        raise HTTPException(404, "该练习已被删除。")
    return [_question(row) for row in rows]


def _save(owner: str, payload: PaperRequest, generated):
    try:
        items = [(note_id, Question.model_validate(data)) for note_id, data in generated.items]
        if (len({_normal(q.question) for _, q in items}) != payload.count
                or {q.kind for _, q in items} != set(payload.kinds)):
            raise ValueError
    except (ValidationError, ValueError):
        raise HTTPException(502, "模型返回的题目或答案不符合要求，未保存练习。请尝试减少题量或更换模型。") from None
    paper_id = str(uuid4())
    with _database(write=True) as db:
        generated.verify(db)
        db.execute("INSERT INTO practice_papers VALUES(?,?,?,?,?)",
                   (paper_id, owner, timestamps.now(), generated.model, payload.difficulty))
        db.executemany("INSERT INTO practice_questions(id,paper_id,note_id,position,data) VALUES(?,?,?,?,?)",
                       [(str(uuid4()), paper_id, note_id, index, q.model_dump_json())
                        for index, (note_id, q) in enumerate(items)])
        return {"id": paper_id, "questions": _paper(db, owner, paper_id)}


@router.post("", status_code=201)
async def create(payload: PaperRequest, owner: courses.Owner, x_expected_model_version: int = Header(ge=0)):
    rules = "\n".join(f"{kind}：{_RULES[kind]}" for kind in payload.kinds)
    prompt = f"""请出一份{_LEVEL[payload.difficulty]}难度的中文练习，题目互不重复，按所选题型均匀分配，每种至少一题。
每题字段包括 kind（只用下面列出的英文标识）、question（题干）、answer（正确答案字符串）、explanation（依据和简明解析）及来源编号 source。
选择题才提供 options 数组，选项内容不带字母序号，按顺序对应 A、B、C、D。简答题才提供 keywords。
题干中不要泄露答案。每题只依赖一篇笔记，不引用其他题的内容。所有字段使用纯文本。
{rules}"""
    generated = await generate_items(owner, payload, x_expected_model_version, prompt)
    return await run_in_threadpool(_save, owner, payload, generated)


@router.get("")
def history(owner: courses.Owner):
    with _database() as db:
        papers = db.execute(f"""SELECT p.id, p.created_at, p.model, p.difficulty, count(*) total,
                   min(n.title) title, count(DISTINCT n.id) sources, max(q.version) attempted
                   {_JOIN} WHERE p.owner_id=? GROUP BY p.id ORDER BY p.created_at DESC""", (owner,))
        runs = db.execute(f"""SELECT r.id, r.created_at, r.retry, count(*) total, sum(a.correct) correct,
                   min(n.title) title, count(DISTINCT n.id) sources
                   {_JOIN} JOIN practice_answers a ON a.question_id=q.id JOIN practice_runs r ON r.id=a.run_id
                   WHERE p.owner_id=? AND r.owner_id=? GROUP BY r.id ORDER BY r.created_at DESC""", (owner, owner))
        return {"papers": [dict(row) for row in papers], "runs": [dict(row) for row in runs]}


@router.get("/mistakes")
def mistakes(owner: courses.Owner, offset: int = Query(0, ge=0, le=1_000_000), kind: Kind | None = None):
    criteria = f"""{_JOIN} {_LATEST} JOIN practice_runs r ON r.id=a.run_id
                   WHERE p.owner_id=? AND a.correct=0"""
    params = [owner]
    if kind:
        criteria += " AND json_extract(q.data,'$.kind')=?"
        params.append(kind)
    with _database() as db:
        total = db.execute("SELECT count(*) " + criteria, params).fetchone()[0]
        rows = db.execute(f"""SELECT {_FIELDS}, a.run_id, a.answer, a.correct {criteria}
                              ORDER BY r.created_at DESC, a.position LIMIT 20 OFFSET ?""", (*params, offset))
        return {"total": total, "questions": [_question(row, graded=True) for row in rows]}


def _run(db: sqlite3.Connection, owner: str, run_id: str):
    rows = db.execute(f"""SELECT {_FIELDS}, a.run_id, a.answer, a.correct {_JOIN}
        JOIN practice_answers a ON a.question_id=q.id JOIN practice_runs r ON r.id=a.run_id
        WHERE p.owner_id=? AND r.owner_id=? AND r.id=? ORDER BY a.position""",
                      (owner, owner, run_id)).fetchall()
    if not rows:
        raise HTTPException(404, "该作答记录已被删除。")
    return [_question(row, graded=True) for row in rows]


@router.post("/submit")
def submit(payload: Submission, owner: courses.Owner):
    ids = [a.id for a in payload.answers]
    if len(set(ids)) != len(ids):
        raise HTTPException(422, "题目重复，请刷新后重新作答。")
    run_id = str(uuid4())
    with _database(write=True) as db:
        if payload.paper_id and {q["id"] for q in _paper(db, owner, payload.paper_id)} != set(ids):
            raise HTTPException(409, "试题已变化，请重新打开练习。")
        rows = db.execute(f"""SELECT {_FIELDS} {_JOIN} {'' if payload.paper_id else _LATEST}
            WHERE p.owner_id=? AND q.id IN ({','.join('?' for _ in ids)})
            {'' if payload.paper_id else 'AND a.correct=0'}""", (owner, *ids))
        items = {row["id"]: row for row in rows}
        if any(a.id not in items or items[a.id]["version"] != a.version for a in payload.answers):
            raise HTTPException(409, "题目或作答记录已变化，请重新打开练习。")
        db.execute("INSERT INTO practice_runs VALUES(?,?,?,?)", (run_id, owner, timestamps.now(), not payload.paper_id))
        for index, entry in enumerate(payload.answers):
            # The item was validated and normalized before saving. Do not
            # strip option prefixes a second time when grading.
            question = Question.model_construct(**json.loads(items[entry.id]["data"]))
            db.execute("UPDATE practice_questions SET version=version+1 WHERE id=?", (entry.id,))
            db.execute("INSERT INTO practice_answers VALUES(?,?,?,?,?,?)", (
                run_id, entry.id, index, entry.version + 1, entry.answer, _grade(question, entry.answer),
            ))
        return _run(db, owner, run_id)


@router.get("/runs/{run_id}")
def get_run(owner: courses.Owner, run_id: str):
    with _database() as db:
        return _run(db, owner, run_id)


@router.get("/{paper_id}")
def get_paper(owner: courses.Owner, paper_id: str):
    with _database() as db:
        return {"id": paper_id, "questions": _paper(db, owner, paper_id)}


@router.delete("/{paper_id}", status_code=204)
def remove(owner: courses.Owner, paper_id: str):
    with _database(write=True) as db:
        if not db.execute("DELETE FROM practice_papers WHERE owner_id=? AND id=?", (owner, paper_id)).rowcount:
            raise HTTPException(404, "该练习已被删除。")
    return Response(status_code=204)
