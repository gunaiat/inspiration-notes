"""Lazy full-text index of immutable excerpts from a note revision."""

from contextlib import closing
import re
import sqlite3
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel

from app import note_chat, note_sources, notes

_LIMIT = 24
# Split mixed strings such as "Git分支" while preserving Latin identifiers and numbers.
_WORDS = re.compile(r"[\u3400-\u9fff]+|[^\W_\u3400-\u9fff]+")


class Passage(BaseModel):
    id: int
    note_id: str
    title: str
    kind: Literal["note", "transcript"]
    seconds: int | None
    text: str


def _tokens(text: str, *, single: bool = False):
    """Pre-tokenize Chinese text into overlapping pairs before SQLite's unicode61 tokenizer."""
    for word in _WORDS.findall(text.casefold()):
        if "\u3400" <= word[0] <= "\u9fff":
            if single or len(word) == 1:
                yield from word
            for i in range(len(word) - 1):
                yield word[i:i + 2]
        else:
            yield word[:80]


def ensure(db: sqlite3.Connection) -> None:
    note_sources._ensure_table(db)
    db.execute(
        """CREATE TABLE IF NOT EXISTS knowledge_docs (
            note_id TEXT PRIMARY KEY REFERENCES notes(id) ON DELETE CASCADE,
            first_id INTEGER, last_id INTEGER
        )"""
    )
    try:
        db.execute(
            """CREATE VIRTUAL TABLE IF NOT EXISTS knowledge_fts USING fts5(
                heading, words, note_id UNINDEXED, kind UNINDEXED, seconds UNINDEXED, excerpt UNINDEXED
            )"""
        )
    except sqlite3.OperationalError as exc:
        if "no such module: fts5" in str(exc).lower():
            raise HTTPException(503, "本机 SQLite 未启用 FTS5，请使用支持全文检索的 Python。") from None
        raise
    # Rows for one document are contiguous within its write transaction. Removing a note,
    # editing it or correcting captions retires those rows in the very same transaction.
    db.execute(
        """CREATE TRIGGER IF NOT EXISTS knowledge_unindex AFTER DELETE ON knowledge_docs BEGIN
               DELETE FROM knowledge_fts WHERE rowid BETWEEN old.first_id AND old.last_id;
           END"""
    )
    for name, event, key in (
        ("edit", "UPDATE OF title, content, owner_id ON notes", "old.id"),
        ("source", "INSERT ON note_sources", "new.note_id"),
        ("correct", "UPDATE OF transcript ON note_sources", "old.note_id"),
        ("remove", "DELETE ON note_sources", "old.note_id"),
    ):
        db.execute(
            f"""CREATE TRIGGER IF NOT EXISTS knowledge_unindex_{name} AFTER {event} BEGIN
                   DELETE FROM knowledge_docs WHERE note_id={key};
               END"""
        )


def _index(db: sqlite3.Connection, owner: str, note_id: str) -> None:
    item = db.execute(
        """SELECT n.title, n.content, s.transcript FROM notes n
           LEFT JOIN note_sources s ON s.note_id=n.id AND s.owner_id=n.owner_id
           WHERE n.owner_id=? AND n.id=? AND NOT EXISTS (
               SELECT 1 FROM knowledge_docs d WHERE d.note_id=n.id
           )""",
        (owner, note_id),
    ).fetchone()
    if not item:
        return
    first = last = None
    heading = " ".join(_tokens(item["title"], single=True))
    body = note_sources._SOURCE_LINE.sub("", item["content"])
    for kind, text in (("note", body), ("transcript", item["transcript"] or "")):
        for excerpt, seconds in note_chat._chunks(text, kind == "transcript"):
            words = " ".join(_tokens(excerpt, single=True))
            last = db.execute(
                "INSERT INTO knowledge_fts VALUES (?, ?, ?, ?, ?, ?)",
                (heading, words, note_id, kind, seconds, excerpt),
            ).lastrowid
            # A title hit should find the note without flooding the results with every subtitle.
            if first is None:
                first = last
                heading = ""
    db.execute("INSERT INTO knowledge_docs VALUES (?, ?, ?)", (note_id, first, last))


def prepare(owner: str, note_ids: list[str]) -> None:
    """Bound each write lock to a single changed note, never the entire library."""
    with closing(notes._connect()) as db:
        with db:
            ensure(db)
        pending = set(note_ids)
        pending.difference_update(row[0] for row in db.execute(
            "SELECT note_id FROM knowledge_docs d JOIN notes n ON d.note_id=n.id WHERE n.owner_id=?", (owner,),
        ))
        for note_id in pending:
            with db:
                db.execute("BEGIN IMMEDIATE")
                _index(db, owner, note_id)


def _sample(db: sqlite3.Connection, owner: str, chosen: dict[int, sqlite3.Row], slots: int) -> None:
    """For high-level questions sample across documents and across the body of each document."""
    ranges = db.execute(
        """SELECT d.first_id, d.last_id FROM knowledge_scope s JOIN notes n ON n.id=s.id
           JOIN knowledge_docs d ON d.note_id=s.id WHERE n.owner_id=? AND d.first_id IS NOT NULL
           ORDER BY n.updated_at DESC, n.id DESC LIMIT ?""", (owner, _LIMIT),
    ).fetchall()
    if not ranges:
        return
    shared, extra = divmod(slots, len(ranges))
    requested = []
    for index, (start, end) in enumerate(ranges):
        count = min(end - start + 1, shared + int(index < extra))
        for i in range(count):
            requested.append(start + round(i * (end - start) / max(1, count - 1)))
    missing = set(requested) - chosen.keys()
    if not missing:
        return
    params = ",".join("?" for _ in missing)
    for row in db.execute(
        f"""SELECT f.rowid, f.note_id, f.kind, f.seconds, f.excerpt, n.title
            FROM knowledge_fts f JOIN notes n ON n.id=f.note_id
            WHERE f.rowid IN ({params}) AND n.owner_id=? AND f.note_id IN knowledge_scope
            ORDER BY n.updated_at DESC, n.id DESC, f.rowid""",
        (*missing, owner),
    ):
        chosen[row["rowid"]] = row


def find(
    db: sqlite3.Connection, owner: str, note_ids: list[str], question: str, *, sample: bool, fallback: bool = False,
) -> list[Passage]:
    # This table is private to the current connection. Restrict by both authenticated
    # owner and selected ids before limiting matches, regardless of the FTS query.
    db.execute("CREATE TEMP TABLE knowledge_scope (id TEXT PRIMARY KEY)")
    db.executemany("INSERT INTO knowledge_scope VALUES (?)", ((id_,) for id_ in note_ids))
    tokens = list(dict.fromkeys(_tokens(question)))[:80]
    hits = []
    if tokens:
        # The tokenizer emits only word characters. Quote even reserved FTS operators.
        match = " OR ".join('"' + token + '"' for token in tokens)
        hits = db.execute(
            """SELECT f.rowid, f.note_id, f.kind, f.seconds, f.excerpt, n.title
               FROM knowledge_fts f JOIN notes n ON n.id=f.note_id
               WHERE knowledge_fts MATCH ? AND n.owner_id=? AND f.note_id IN knowledge_scope
               ORDER BY bm25(knowledge_fts, 2.5, 1.0), f.rowid LIMIT 300""",
            (match, owner),
        ).fetchall()

    # Favor evidence from different notes before additional excerpts from one long transcript.
    distinct = {}
    for row in hits:
        distinct.setdefault(row["note_id"], row)
    chosen = {row["rowid"]: row for row in list(distinct.values())[:_LIMIT]}
    if (sample or (fallback and not hits)) and len(chosen) < _LIMIT:
        # Keep at least half of the budget available for ranked hits if there are enough.
        ranked_budget = min(len(hits), max(len(chosen), _LIMIT // 2))
        _sample(db, owner, chosen, _LIMIT - ranked_budget)
    for row in hits:
        if len(chosen) >= _LIMIT:
            break
        chosen[row["rowid"]] = row
    return [
        Passage(id=i, note_id=row["note_id"], title=row["title"], kind=row["kind"],
                seconds=row["seconds"], text=row["excerpt"])
        for i, row in enumerate(chosen.values(), 1)
    ]
