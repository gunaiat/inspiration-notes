"""Lazy full-text index of immutable excerpts from a note revision."""

from contextlib import closing
import re
import sqlite3
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel

from app import knowledge_vectors, local_embeddings, note_chat, note_sources, notes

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
    match: Literal["keyword", "semantic", "hybrid", "sample"] = "keyword"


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
    knowledge_vectors.ensure(db)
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
        prepared = {row[0] for row in db.execute(
            """SELECT d.note_id FROM knowledge_vector_docs d JOIN notes n ON d.note_id=n.id
               WHERE n.owner_id=? AND d.version=?""", (owner, local_embeddings.INDEX_VERSION),
        )}
        for note_id in note_ids:
            if note_id in prepared:
                continue
            with db:
                db.execute("BEGIN IMMEDIATE")
                _index(db, owner, note_id)
                knowledge_vectors.bind(db, owner, note_id)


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


def _keywords(db: sqlite3.Connection, owner: str, tokens: list[str]) -> list[sqlite3.Row]:
    # bm25() uses statistics from its entire FTS table, even for a filtered
    # SELECT. Reuse the permanent table only when it exactly covers this scope.
    # Otherwise keep a contentless ranking table private to this connection.
    outside = db.execute(
        """SELECT 1 FROM knowledge_docs d JOIN notes n ON n.id=d.note_id
           WHERE d.first_id IS NOT NULL AND (n.owner_id IS NOT ? OR d.note_id NOT IN knowledge_scope)
           LIMIT 1""", (owner,),
    ).fetchone()
    index = "knowledge_fts"
    if outside:
        db.execute("CREATE VIRTUAL TABLE temp.knowledge_rank USING fts5(heading, words, content='')")
        db.execute(
            """INSERT INTO knowledge_rank(rowid, heading, words)
               SELECT f.rowid, f.heading, f.words FROM knowledge_scope s CROSS JOIN notes n ON n.id=s.id
               CROSS JOIN knowledge_docs d ON d.note_id=s.id
               CROSS JOIN knowledge_fts f ON f.rowid BETWEEN d.first_id AND d.last_id
               WHERE n.owner_id=? AND f.note_id=s.id""", (owner,),
        )
        index = "knowledge_rank"
    # The tokenizer emits only word characters. Quote even reserved FTS operators.
    match = " OR ".join('"' + token + '"' for token in tokens)
    rows = db.execute(
        f"""SELECT f.rowid, f.note_id, f.kind, f.seconds, f.excerpt, n.title
            FROM {index} idx JOIN knowledge_fts f ON f.rowid=idx.rowid JOIN notes n ON n.id=f.note_id
            WHERE idx.{index} MATCH ? AND n.owner_id=? AND f.note_id IN knowledge_scope
            ORDER BY bm25(idx.{index}, 2.5, 1.0), f.rowid""", (match, owner),
    )
    unique = {}
    for row in rows:
        unique.setdefault((row["note_id"], row["kind"], row["excerpt"]), row)
        if len(unique) >= 300:
            break
    return list(unique.values())


def _fuse(db: sqlite3.Connection, owner: str, hits: list[sqlite3.Row], scores: dict[int, float]):
    """Weighted reciprocal ranks, with a stricter floor for vector-only matches."""
    rows = {row["rowid"]: row for row in hits}
    # Never inject a weak nearest neighbour into an otherwise empty search or prompt.
    semantic = [key for key, score in scores.items() if score >= (0.45 if key in rows else 0.54)]
    missing = [key for key in semantic if key not in rows]
    ranks = {key: 1 / (5 + i) for i, key in enumerate(rows, 1)}
    labels = dict.fromkeys(rows, "keyword")
    if missing:
        params = ",".join("?" for _ in missing)
        for row in db.execute(
            f"""SELECT f.rowid, f.note_id, f.kind, f.seconds, f.excerpt, n.title
                FROM knowledge_fts f JOIN notes n ON n.id=f.note_id
                WHERE f.rowid IN ({params}) AND n.owner_id=? AND f.note_id IN knowledge_scope""",
            (*missing, owner),
        ):
            rows[row["rowid"]] = row
    for i, key in enumerate(semantic, 1):
        labels[key] = "hybrid" if key in ranks else "semantic"
        ranks[key] = ranks.get(key, 0) + 0.9 / (5 + i)
    unique = {}
    for key in sorted(rows, key=ranks.__getitem__, reverse=True):
        row = rows[key]
        unique.setdefault((row["note_id"], row["kind"], row["excerpt"]), row)
    return list(unique.values()), labels


def find(
    db: sqlite3.Connection, owner: str, note_ids: list[str], question: str, *, sample: bool, fallback: bool = False,
) -> tuple[list[Passage], str]:
    # This table is private to the current connection. Restrict by both authenticated
    # owner and selected ids before limiting matches, regardless of the FTS query.
    db.execute("CREATE TEMP TABLE knowledge_scope (id TEXT PRIMARY KEY)")
    db.executemany("INSERT INTO knowledge_scope VALUES (?)", ((id_,) for id_ in note_ids))
    tokens = list(dict.fromkeys(_tokens(question)))[:80]
    hits = _keywords(db, owner, tokens) if tokens else []
    scores, message = knowledge_vectors.nearest(db, owner, question)
    hits, labels = _fuse(db, owner, hits, scores if tokens else {})
    # Surface three distinct notes first, then allow a strong second piece of evidence
    # to outrank a weak match elsewhere. Overviews and FTS-only searches keep M0 coverage.
    distinct = {}
    for row in hits:
        distinct.setdefault(row["note_id"], row)
    diversity = 3 if scores and not sample else _LIMIT
    chosen = {row["rowid"]: row for row in list(distinct.values())[:diversity]}
    if (sample or (fallback and not hits)) and len(chosen) < _LIMIT:
        # Keep at least half of the budget available for ranked hits if there are enough.
        ranked_budget = min(len(hits), max(len(chosen), _LIMIT // 2))
        _sample(db, owner, chosen, _LIMIT - ranked_budget)
    for row in hits:
        if len(chosen) >= _LIMIT:
            break
        chosen[row["rowid"]] = row
    passages = []
    seen = set()
    for key, row in chosen.items():
        identity = (row["note_id"], row["kind"], row["excerpt"])
        if identity in seen:
            continue
        seen.add(identity)
        passages.append(Passage(id=len(passages) + 1, note_id=row["note_id"], title=row["title"],
                                kind=row["kind"], seconds=row["seconds"], text=row["excerpt"],
                                match=labels.get(key, "sample")))
    return passages, message
