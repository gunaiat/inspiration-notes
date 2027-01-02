"""Measure the single index worker and exact vector scan on disposable SQLite databases."""

from contextlib import closing, contextmanager
import os
from pathlib import Path
import platform
import sqlite3
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter
from unittest.mock import patch

from app import database, knowledge_index, knowledge_vectors, local_embeddings, notes

OWNER = "capacity"
QUESTION = "如何撤销已经推送的提交"
SENTENCE = "已推送的错误提交可以创建反向提交来撤销，保留团队共享的分支历史。"


@contextmanager
def corpus(count: int, per_note: int, chars: int):
    """Use the application's actual FTS rows, digest bindings and note ownership."""
    if count % per_note:
        raise ValueError("Expected whole notes")
    ids = [f"note-{i:04}" for i in range(count // per_note)]
    with TemporaryDirectory() as folder, patch.dict(os.environ, {
        "INSPIRATION_NOTES_DB_PATH": str(Path(folder) / "capacity.sqlite3"),
    }):
        with closing(notes._connect()) as db, db:
            knowledge_index.ensure(db)
            for i, note_id in enumerate(ids):
                db.execute(
                    "INSERT INTO notes(id,title,content,created_at,updated_at,owner_id) VALUES (?,?,'','1','1',?)",
                    (note_id, note_id, OWNER),
                )
                text = (SENTENCE * (chars // len(SENTENCE) + 1))[:chars - 6]
                transcript = "\n".join(
                    f"[00:{j // 60:02}:{j % 60:02}] {text}{i * per_note + j:06}" for j in range(per_note)
                )
                db.execute(
                    """INSERT INTO note_sources(note_id,owner_id,url,title,duration,transcript,kind,template_id)
                       VALUES (?,?,'https://example.invalid/',?,?,?,'captions','course')""",
                    (note_id, OWNER, note_id, per_note, transcript),
                )
        knowledge_index.prepare(OWNER, ids)
        with closing(database.connect()) as db:
            if db.execute("SELECT count(*) FROM knowledge_vectors").fetchone()[0] != count:
                raise RuntimeError("Unexpected number of unique passages")
        yield ids


def indexing(encoder, chars: int):
    count = 128
    encoder.encode(SENTENCE)
    rates, batches = [], []
    for _ in range(3):
        with corpus(count, count, chars):
            start = perf_counter()
            while True:
                before = perf_counter()
                with closing(database.connect()) as db:
                    more = knowledge_vectors._batch(db, OWNER, encoder)
                if not more:
                    break
                batches.append(1000 * (perf_counter() - before))
            rates.append(count / (perf_counter() - start))
            with closing(database.connect()) as db:
                ready = db.execute(
                    "SELECT count(*) FROM knowledge_vectors WHERE failed=0 AND length(embedding)=?",
                    (local_embeddings.DIMENSION * 4,),
                ).fetchone()[0]
                if ready != count:
                    raise RuntimeError("Incomplete indexing")
    print(f"{chars} chars, 3 x {count}: {median(rates):.1f} passages/s, "
          f"{len(batches)} batches median/max {median(batches):.1f}/{max(batches):.1f} ms", flush=True)


def scanning(encoder, count: int):
    import numpy as np

    rng = np.random.default_rng(38)
    query = knowledge_vectors._VECTOR.unpack(encoder.encode(QUESTION, query=True))
    with corpus(count, 100, 40) as ids, closing(database.connect()) as db:
        # Only similarity and SQLite IO are timed here. Pre-fill distinct unit
        # vectors without doing 50k inference calls or retaining them in memory.
        with db:
            rows = db.execute("SELECT rowid FROM knowledge_vectors ORDER BY rowid")
            while batch := rows.fetchmany(256):
                vectors = rng.standard_normal((len(batch), local_embeddings.DIMENSION), dtype=np.float32)
                vectors /= np.linalg.norm(vectors, axis=1, keepdims=True)
                db.executemany(
                    "UPDATE knowledge_vectors SET embedding=? WHERE rowid=?",
                    ((vector.astype("<f4").tobytes(), row[0]) for vector, row in zip(vectors, batch)),
                )
            db.execute("CREATE TEMP TABLE knowledge_scope(id TEXT PRIMARY KEY)")
            db.executemany("INSERT INTO knowledge_scope VALUES (?)", ((key,) for key in ids))
        times = []
        for _ in range(8):
            start = perf_counter()
            scores = knowledge_vectors._scan(db, OWNER, query)
            times.append(1000 * (perf_counter() - start))
            if len(scores) != 300:
                raise RuntimeError("Expected 300 matches")
        start = perf_counter()
        matches, message = knowledge_vectors.nearest(db, OWNER, QUESTION)
        elapsed = 1000 * (perf_counter() - start)
        limited = count > knowledge_vectors.SEMANTIC_LIMIT
        if (limited and (matches or not message)) or (not limited and (message or matches != scores)):
            raise RuntimeError("Unexpected production scan policy")
        print(f"{count} vectors, 7 warm scans median/max {median(times[1:]):.1f}/{max(times[1:]):.1f} ms, "
              f"nearest {'fallback' if limited else 'hybrid'} {elapsed:.2f} ms", flush=True)


if __name__ == "__main__":
    encoder = local_embeddings.encoder()
    if encoder is None:
        raise SystemExit(f"Local semantic model unavailable: {local_embeddings.model_status()}")
    print(f"{platform.system()}, Python {platform.python_version()}, SQLite {sqlite3.sqlite_version}, "
          f"{local_embeddings.NAME}, {local_embeddings.DIMENSION} dimensions", flush=True)
    for length in (40, 400):
        indexing(encoder, length)
    for size in (10_000, 50_000):
        scanning(encoder, size)
