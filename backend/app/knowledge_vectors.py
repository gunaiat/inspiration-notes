"""Private incremental passage embeddings. The worker never holds a DB lock during inference."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from hashlib import sha256
from heapq import nlargest
from operator import mul
from pathlib import Path
import sqlite3
import struct
from threading import Lock

from app import database, local_embeddings as model

_VECTOR = struct.Struct(f"<{model.DIMENSION}f")
SEMANTIC_LIMIT = 10_000
_MODEL_MESSAGES = {
    "disabled": "本机语义检索已关闭",
    "missing": "本机向量模型未安装或缺少文件",
    "corrupt": "本机向量模型文件损坏或版本不匹配",
    "runtime_missing": "本机缺少向量模型运行依赖",
    "runtime_error": "本机向量模型加载失败",
}
_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="knowledge-index")
_lock = Lock()
_active: set[tuple[Path, str]] = set()


def ensure(db: sqlite3.Connection) -> None:
    # Only an opaque digest and its vector survive a revision for reuse. The FK
    # to knowledge_docs drops every searchable binding in the edit transaction.
    db.execute(
        """CREATE TABLE IF NOT EXISTS knowledge_vector_docs (
            note_id TEXT PRIMARY KEY REFERENCES knowledge_docs(note_id) ON DELETE CASCADE,
            version TEXT NOT NULL
        )"""
    )
    db.execute(
        """CREATE TABLE IF NOT EXISTS knowledge_vectors (
            note_id TEXT NOT NULL REFERENCES notes(id) ON DELETE CASCADE,
            digest BLOB NOT NULL, embedding BLOB, failed INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY(note_id, digest)
        )"""
    )
    db.execute(
        """CREATE TABLE IF NOT EXISTS knowledge_parts (
            fts_id INTEGER PRIMARY KEY,
            note_id TEXT NOT NULL REFERENCES knowledge_docs(note_id) ON DELETE CASCADE,
            digest BLOB NOT NULL,
            FOREIGN KEY (note_id, digest) REFERENCES knowledge_vectors(note_id, digest) ON DELETE CASCADE
        )"""
    )
    db.execute("CREATE INDEX IF NOT EXISTS knowledge_parts_note ON knowledge_parts(note_id, digest)")
    db.execute(
        """CREATE INDEX IF NOT EXISTS knowledge_pending ON knowledge_vectors(note_id)
           WHERE embedding IS NULL AND failed=0"""
    )
    db.execute(
        """CREATE TRIGGER IF NOT EXISTS knowledge_vector_transfer AFTER UPDATE OF owner_id ON notes
           WHEN NEW.owner_id IS NOT OLD.owner_id BEGIN
               DELETE FROM knowledge_vectors WHERE note_id=old.id;
           END"""
    )


def _text(row: sqlite3.Row) -> str:
    return (row["title"] + " " if row["heading"] and row["kind"] == "note" else "") + row["excerpt"]


def bind(db: sqlite3.Connection, owner: str, note_id: str) -> None:
    """Bind a new or pre-M1 FTS revision. An identical passage need only be encoded once per note."""
    doc = db.execute(
        """SELECT d.first_id, d.last_id, n.title FROM knowledge_docs d JOIN notes n ON n.id=d.note_id
           WHERE n.owner_id=? AND d.note_id=?""", (owner, note_id),
    ).fetchone()
    if not doc:
        return
    rows = db.execute(
        """SELECT rowid, kind, heading, excerpt, ? AS title FROM knowledge_fts
           WHERE rowid BETWEEN ? AND ? AND note_id=?""", (doc["title"], doc["first_id"], doc["last_id"], note_id),
    )
    parts = [(row["rowid"], note_id, sha256((model.INDEX_VERSION + _text(row)).encode()).digest()) for row in rows]
    db.execute("DELETE FROM knowledge_parts WHERE note_id=?", (note_id,))
    db.executemany("INSERT OR IGNORE INTO knowledge_vectors(note_id,digest) VALUES (?,?)",
                   ((note_id, digest) for _, _, digest in parts))
    db.executemany("INSERT INTO knowledge_parts VALUES (?,?,?)", parts)
    db.execute("INSERT OR REPLACE INTO knowledge_vector_docs VALUES (?,?)", (note_id, model.INDEX_VERSION))
    db.execute(
        """DELETE FROM knowledge_vectors WHERE note_id=? AND digest NOT IN
           (SELECT digest FROM knowledge_parts WHERE note_id=?)""", (note_id, note_id),
    )


def _batch(db: sqlite3.Connection, owner: str, encoder: model.Encoder) -> bool:
    rows = db.execute(
        """SELECT v.note_id, v.digest, f.heading, f.kind, f.excerpt, n.title
           FROM knowledge_vectors v JOIN notes n ON n.id=v.note_id
           JOIN knowledge_fts f ON f.rowid=(
               SELECT p.fts_id FROM knowledge_parts p WHERE p.note_id=v.note_id AND p.digest=v.digest LIMIT 1
           )
           WHERE n.owner_id=? AND v.embedding IS NULL AND v.failed=0 LIMIT 16""", (owner,),
    ).fetchall()
    if not rows:
        return False
    updates = []
    for row in rows:
        try:
            value = encoder.encode(_text(row))
            if len(value) != _VECTOR.size:
                raise ValueError("Unexpected vector size")
        except Exception:
            value = None
        updates.append((value, int(value is None), row["note_id"], row["digest"], owner))
    # Compare the actual binding, not just the (reusable) FTS rowid. An edit,
    # transfer or deletion during inference must not resurrect stale results.
    with db:
        db.executemany(
            """UPDATE knowledge_vectors AS v SET embedding=?, failed=?
               WHERE note_id=? AND digest=? AND embedding IS NULL AND EXISTS (
                   SELECT 1 FROM knowledge_parts p JOIN notes n ON n.id=p.note_id
                   WHERE p.note_id=v.note_id AND p.digest=v.digest AND n.owner_id=?
               )""", updates,
        )
    return True


def _work(key: tuple[Path, str], encoder: model.Encoder) -> None:
    path, owner = key
    more = False
    try:
        with closing(database.connect(path)) as db:
            more = _batch(db, owner, encoder)
    except sqlite3.Error:
        # A busy database can be retried by the next status read.
        return
    finally:
        with _lock:
            _active.discard(key)
            if more:
                # Round-robin small batches across active users.
                _executor.submit(_work, key, encoder)
                _active.add(key)


def schedule(owner: str) -> None:
    encoder = model.encoder()
    if encoder is None:
        return
    key = (database.database_path(), owner)
    with _lock:
        if key not in _active:
            _executor.submit(_work, key, encoder)
            _active.add(key)


def _fallback(status: str) -> str:
    return _MODEL_MESSAGES.get(status, "本机向量模型不可用") + "，已使用关键词检索。"


def progress(owner: str, *, retry: bool = False) -> dict:
    with closing(database.connect()) as db, db:
        if retry:
            db.execute(
                """UPDATE knowledge_vectors SET failed=0, embedding=NULL
                   WHERE (failed=1 OR length(embedding) != ?) AND note_id IN
                   (SELECT id FROM notes WHERE owner_id=?)""", (_VECTOR.size, owner),
            )
        total, ready, failed = db.execute(
            """SELECT count(*), count(*) FILTER (WHERE length(v.embedding)=?),
                      count(*) FILTER (WHERE v.failed=1 OR length(v.embedding) != ?)
               FROM notes n JOIN knowledge_parts p ON p.note_id=n.id
               JOIN knowledge_vectors v USING(note_id,digest) WHERE n.owner_id=?""", (_VECTOR.size, _VECTOR.size, owner),
        ).fetchone()
    availability = model.model_status(retry=retry)
    if not total:
        state, message = "empty", "添加笔记后会自动建立本地索引。"
    elif availability != "ready":
        state, message = "unavailable", _fallback(availability)
    elif ready + failed < total:
        schedule(owner)
        state, message = "indexing", "正在本机建立索引，未就绪的范围暂用关键词检索。"
    elif failed:
        state, message = "failed", "部分片段索引失败，受影响的范围暂用关键词检索。"
    else:
        state, message = "ready", ""
    return dict(status=state, model=model.NAME, model_status=availability, semantic_limit=SEMANTIC_LIMIT,
                total=total, ready=ready, failed=failed, message=message)


def ready_vectors(db: sqlite3.Connection, owner: str, note_ids: list[str]) -> dict[int, tuple[float, ...]]:
    if not note_ids or model.encoder() is None:
        return {}
    ids = ",".join("?" for _ in note_ids)
    return {key: _VECTOR.unpack(data) for key, data in db.execute(
        f"""SELECT p.fts_id, v.embedding FROM knowledge_parts p JOIN notes n ON p.note_id=n.id
            JOIN knowledge_vectors v USING(note_id,digest)
            WHERE n.owner_id=? AND p.note_id IN ({ids}) AND length(v.embedding)=?""",
        (owner, *note_ids, _VECTOR.size),
    )}


def nearest(db: sqlite3.Connection, owner: str, question: str) -> tuple[dict[int, float], str]:
    """Rank only the authenticated scope. An incomplete scope uses FTS consistently."""
    # Each note's FTS rows are contiguous. Count the selection without reading
    # vectors or silently dropping passages at the end of a large library.
    total = db.execute(
        """SELECT coalesce(sum(d.last_id - d.first_id + 1), 0)
           FROM knowledge_scope s CROSS JOIN notes n ON n.id=s.id
           CROSS JOIN knowledge_docs d ON d.note_id=s.id WHERE n.owner_id=?""", (owner,),
    ).fetchone()[0]
    if total > SEMANTIC_LIMIT:
        return {}, f"所选范围超过 {SEMANTIC_LIMIT:,} 个片段，已使用关键词检索。可选择较小的文件夹或自选笔记后再试。"
    encoder = model.encoder()
    if encoder is None:
        return {}, _fallback(model.model_status())
    pending = db.execute(
        """SELECT max(v.failed) FROM knowledge_scope s CROSS JOIN notes n ON n.id=s.id
           CROSS JOIN knowledge_parts p ON p.note_id=s.id CROSS JOIN knowledge_vectors v USING(note_id,digest)
           WHERE n.owner_id=? AND v.embedding IS NULL""", (owner,),
    ).fetchone()[0]
    if pending is not None:
        schedule(owner)
        if pending:
            return {}, "范围内有片段索引失败，已使用关键词检索。请重试失败项。"
        return {}, "所选范围的语义索引尚未就绪，已使用关键词检索。"
    try:
        query = _VECTOR.unpack(encoder.encode(question, query=True))
    except Exception:
        return {}, "本机语义检索暂不可用，已使用关键词检索。"
    try:
        return _scan(db, owner, query), ""
    except struct.error:
        return {}, "向量数据不完整，已使用关键词检索。请重试失败项。"


def _scan(db: sqlite3.Connection, owner: str, query: tuple[float, ...]) -> dict[int, float]:
    """Stream a ready selection, retaining only the top 300 (earlier FTS id wins ties)."""
    rows = db.execute(
        """SELECT p.fts_id, v.embedding FROM knowledge_scope s CROSS JOIN notes n ON n.id=s.id
           CROSS JOIN knowledge_parts p ON p.note_id=s.id CROSS JOIN knowledge_vectors v USING(note_id,digest)
           WHERE n.owner_id=? AND p.fts_id=(
               SELECT min(fts_id) FROM knowledge_parts WHERE note_id=p.note_id AND digest=p.digest
           )""", (owner,),
    )
    scores = ((key, sum(map(mul, query, _VECTOR.unpack(value)))) for key, value in rows)
    return dict(nlargest(300, scores, key=lambda item: (item[1], -item[0])))
