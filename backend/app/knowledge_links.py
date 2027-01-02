"""Private, undirected note links and recommendations grounded in current passages."""

from collections import Counter, defaultdict
from contextlib import closing
from hashlib import sha256
import math
import re
import sqlite3
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel

from app import knowledge_index, knowledge_vectors, notes
from app.knowledge import Identifier, Owner
from app.knowledge_index import Passage
from app.local_access import PrivateInputRoute, require_local_request

router = APIRouter(
    prefix="/api/knowledge", tags=["knowledge"], dependencies=[Depends(require_local_request)],
    route_class=PrivateInputRoute,
)


class Relation(BaseModel):
    id: str
    title: str
    reason: str
    topics: list[str]
    source: Passage | None
    target: Passage | None


class Relations(BaseModel):
    links: list[Relation]
    suggestions: list[Relation]
    indexing: bool = False


def _ensure(db: sqlite3.Connection) -> None:
    # One row per unordered pair. Never persist excerpts, names or embeddings in the graph.
    db.execute(
        """CREATE TABLE IF NOT EXISTS knowledge_links (
            owner_id TEXT NOT NULL REFERENCES auth_users(id) ON DELETE CASCADE,
            first_id TEXT NOT NULL REFERENCES notes(id) ON DELETE CASCADE,
            second_id TEXT NOT NULL REFERENCES notes(id) ON DELETE CASCADE,
            state TEXT NOT NULL CHECK(state IN ('linked','ignored')),
            CHECK(first_id < second_id), PRIMARY KEY(owner_id, first_id, second_id)
        )"""
    )
    db.execute("CREATE INDEX IF NOT EXISTS knowledge_links_first ON knowledge_links(first_id)")
    db.execute("CREATE INDEX IF NOT EXISTS knowledge_links_second ON knowledge_links(second_id)")
    db.execute(
        """CREATE TRIGGER IF NOT EXISTS knowledge_link_transfer AFTER UPDATE OF owner_id ON notes
           WHEN NEW.owner_id IS NOT OLD.owner_id BEGIN
               DELETE FROM knowledge_links WHERE first_id=old.id OR second_id=old.id;
           END"""
    )


def _change(owner: str, note_id: str, other_id: str, action: Literal["linked", "ignored", "unlink"]) -> Response:
    if note_id == other_id:
        raise HTTPException(422, "请选择另一篇笔记。")
    pair = (owner, *sorted((note_id, other_id)))
    with closing(notes._connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT COUNT(*) FROM notes WHERE owner_id=? AND id IN (?, ?)", pair).fetchone()[0] != 2:
            raise HTTPException(404, "Note not found")
        _ensure(db)
        if action == "unlink":
            db.execute(
                "DELETE FROM knowledge_links WHERE owner_id=? AND first_id=? AND second_id=? AND state='linked'", pair,
            )
        else:
            result = db.execute(
                """INSERT INTO knowledge_links (owner_id, first_id, second_id, state) VALUES (?, ?, ?, ?)
                   ON CONFLICT(owner_id, first_id, second_id) DO UPDATE SET state=excluded.state
                   WHERE excluded.state='linked' OR knowledge_links.state='ignored'""",
                (*pair, action),
            )
            # A stale suggestion on another tab must not overwrite a confirmed link.
            if not result.rowcount:
                raise HTTPException(409, "Already linked")
    return Response(status_code=204)


@router.put("/relations/{note_id}/{other_id}", status_code=204)
def link(note_id: Identifier, other_id: Identifier, owner: Owner) -> Response:
    return _change(owner, note_id, other_id, "linked")


@router.delete("/relations/{note_id}/{other_id}", status_code=204)
def unlink(note_id: Identifier, other_id: Identifier, owner: Owner) -> Response:
    return _change(owner, note_id, other_id, "unlink")


@router.put("/relations/{note_id}/{other_id}/ignore", status_code=204)
def ignore(note_id: Identifier, other_id: Identifier, owner: Owner) -> Response:
    return _change(owner, note_id, other_id, "ignored")


# Headings from generated templates and short function words are weak evidence.
_FILLER = re.compile(
    r"课程笔记|详细笔记|核心概念|学习目标|课后自测|核心观点|注意事项|"
    r"笔记|课程|内容|总结|摘要|视频|第一|可以|需要|使用|通过|如何|这个|一个|我们|然后|"
    r"例如|常见|以上|主要|开始|结束|完成|保留|检查|一次|同时|[的了是和与或把在将也]"
)
_STOP = set("the and for with from how are you this that can not has was have into your what when use using "
            "to of is it in or an on at by be as if do".split())


def _terms(text: str) -> set[str]:
    return {t for t in knowledge_index._tokens(_FILLER.sub(" ", text))
            if len(t) > 1 and not t.isdigit() and t not in _STOP}


def _topics(text: str, other: str, shared: set[str]) -> list[str]:
    """Join adjacent Chinese bigrams only when the phrase occurs in both excerpts."""
    topics = {}
    for word in knowledge_index._WORDS.findall(_FILLER.sub(" ", text)):
        if word.casefold() in shared:
            topics.setdefault(word.casefold(), word)
        elif "\u3400" <= word[0] <= "\u9fff":
            i = 0
            while i + 1 < len(word):
                if word[i:i + 2] not in shared:
                    i += 1
                    continue
                end = i + 2
                while (end < min(len(word), i + 10) and word[end - 1:end + 1] in shared
                       and word[i:end + 1] in other):
                    end += 1
                topics[word[i:end]] = word[i:end]
                i = end
    return sorted(topics.values(), key=len, reverse=True)[:3]


def _rows(db: sqlite3.Connection, doc: sqlite3.Row) -> list[sqlite3.Row]:
    if doc["first_id"] is None:
        return []
    return db.execute(
        """SELECT rowid, kind, seconds, excerpt FROM knowledge_fts
           WHERE rowid BETWEEN ? AND ? AND note_id=? ORDER BY rowid""",
        (doc["first_id"], doc["last_id"], doc["id"]),
    ).fetchall()


def _fingerprint(rows: list[sqlite3.Row]) -> bytes:
    digest = sha256()
    for row in rows:
        digest.update(" ".join(row["excerpt"].split()).casefold().encode())
        digest.update(b"\0")
    return digest.digest()


def _passage(number: int, doc: sqlite3.Row, row: sqlite3.Row, match: str) -> Passage:
    return Passage(id=number, note_id=doc["id"], title=doc["title"], kind=row["kind"],
                   seconds=row["seconds"], text=row["excerpt"], match=match)


def _cosine(a, b) -> float:
    # Stored BGE vectors are already normalized. Python 3.11 lacks sumprod.
    if hasattr(math, "sumprod"):
        return math.sumprod(a, b)
    return sum(x * y for x, y in zip(a, b))


class _Source:
    """Keep matching linear in candidate passages, even for two long transcripts."""

    def __init__(self, doc: sqlite3.Row, rows: list[sqlite3.Row], vectors: dict[int, tuple[float, ...]]):
        self.doc = doc
        self.rows = rows
        self.title = _terms(doc["title"])
        self.terms = [_terms(row["excerpt"]) for row in rows]
        self.positions = defaultdict(list)
        for i, terms in enumerate(self.terms):
            for term in terms:
                if len(self.positions[term]) < 6:
                    self.positions[term].append(i)
        self.vectors = {i: vectors[row["rowid"]] for i, row in enumerate(rows) if row["rowid"] in vectors}
        # Check a bounded spread of semantic anchors plus the best lexical match.
        indices = list(self.vectors)
        self.anchors = indices if len(indices) <= 6 else [indices[round(j * (len(indices) - 1) / 5)] for j in range(6)]

    def match(
        self, doc: sqlite3.Row, rows: list[sqlite3.Row], vectors: dict[int, tuple[float, ...]],
    ) -> tuple[float, Relation]:
        best = 0.0
        source = target = None
        topics = []
        named = self.title & _terms(doc["title"])
        for row in rows:
            terms = _terms(row["excerpt"])
            if not terms:
                continue
            counts = Counter(i for term in sorted(terms) for i in self.positions.get(term, ()))
            vector = vectors.get(row["rowid"])
            candidates = [i for i, _ in counts.most_common(2)]
            if vector is not None:
                candidates.extend(i for i in self.anchors if i not in candidates)
            for i in candidates:
                text = self.rows[i]["excerpt"]
                if not self.terms[i]:
                    continue
                shared = terms & self.terms[i]
                overlap = len(shared) / math.sqrt(len(terms) * len(self.terms[i]))
                semantic = _cosine(vector, self.vectors[i]) if vector is not None and i in self.vectors else 0.0
                # One common word needs support from both titles or a close semantic match.
                distinct = len(shared) >= 2 and (overlap >= .22 or any(len(t) >= 3 for t in shared))
                lexical = bool(named & shared) or (overlap >= .1 and (len(shared) >= 3 or distinct))
                related = min(len(text), len(row["excerpt"])) >= 5 and (
                    semantic >= .79 or semantic >= .72 and overlap >= .05
                )
                score = overlap + min(len(shared), 5) * .05 + max(0.0, semantic - .55)
                if score > best and (lexical or related):
                    best = score
                    match = "keyword" if not related else "hybrid" if lexical else "semantic"
                    source, target = _passage(1, self.doc, self.rows[i], match), _passage(2, doc, row, match)
                    topics = _topics(text, row["excerpt"], shared)
        reason = "两段内容都提到" + "、".join(topics) if topics else "两段内容语义相近"
        return best, Relation(id=doc["id"], title=doc["title"], topics=topics, source=source, target=target,
                              reason=reason if best else "手动关联")


def _batches(docs):
    """Bound both SQLite parameters and the number of embeddings resident at once."""
    group = []
    size = 0
    for doc in docs:
        count = (doc["last_id"] or 0) - (doc["first_id"] or 0) + 1
        if group and (size + count > 1500 or len(group) >= 500):
            yield group
            group, size = [], 0
        group.append(doc)
        size += count
    if group:
        yield group


@router.get("/relations/{note_id}")
def relations(note_id: Identifier, owner: Owner) -> Relations:
    with closing(notes._connect()) as db:
        ids = [r[0] for r in db.execute("SELECT id FROM notes WHERE owner_id=?", (owner,))]
        if note_id not in ids:
            raise HTTPException(404, "Note not found")
        _ensure(db)
    knowledge_index.prepare(owner, ids)
    indexing = knowledge_vectors.progress(owner)["status"] == "indexing"
    with closing(notes._connect()) as db, db:
        db.execute("BEGIN")
        docs = {r["id"]: r for r in db.execute(
            """SELECT n.id, n.title, d.first_id, d.last_id FROM notes n
               LEFT JOIN knowledge_docs d ON d.note_id=n.id
               WHERE n.owner_id=? ORDER BY n.updated_at DESC, n.id""", (owner,),
        )}
        current = docs.pop(note_id, None)
        if current is None:
            raise HTTPException(404, "Note not found")
        if not docs:
            return Relations(links=[], suggestions=[])
        states = dict(db.execute(
            """SELECT CASE WHEN first_id=? THEN second_id ELSE first_id END, state FROM knowledge_links
               WHERE owner_id=? AND (first_id=? OR second_id=?)""", (note_id, owner, note_id, note_id),
        ))
        source = _Source(current, _rows(db, current), knowledge_vectors.ready_vectors(db, owner, [note_id]))
        excluded = {_fingerprint(source.rows)}
        links, ranked = [], []
        for batch in _batches(docs.values()):
            targets = [r["id"] for r in batch if states.get(r["id"]) != "ignored"]
            vectors = knowledge_vectors.ready_vectors(db, owner, targets) if source.vectors else {}
            for doc in batch:
                rows = _rows(db, doc)
                fingerprint = _fingerprint(rows)
                state = states.get(doc["id"])
                if state:
                    excluded.add(fingerprint)
                if state == "ignored" or (not state and fingerprint in excluded):
                    continue
                score, item = source.match(doc, rows, vectors)
                if state == "linked":
                    links.append(item)
                elif score:
                    ranked.append((score, fingerprint, item))
        suggestions = []
        for _, fingerprint, item in sorted(ranked, key=lambda match: -match[0]):
            if fingerprint not in excluded:
                suggestions.append(item)
                excluded.add(fingerprint)
                if len(suggestions) == 5:
                    break
        return Relations(links=links, suggestions=suggestions, indexing=indexing)
