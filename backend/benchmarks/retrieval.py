"""Compare keyword and local hybrid retrieval on the same isolated, synthetic corpus."""

import argparse
from contextlib import closing
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from unittest.mock import patch

DATA = json.loads(Path(__file__).with_name("retrieval.json").read_text(encoding="utf8"))
NOTES, PAIRS = DATA["notes"], DATA["pairs"]
QUERIES = [(pair, mode) for pair in PAIRS for mode in ("exact", "rewrite")]


def rank(pair, results):
    """A relevant title or a different passage from the same note is not a hit."""
    for position, (note, kind, text) in enumerate(results, 1):
        if (note, kind) == (pair["note"], pair["kind"]) and pair["evidence"] in text:
            return position
    return None


def print_report(ranks):
    for i, pair in enumerate(PAIRS):
        exact, rewrite = ranks[i * 2:i * 2 + 2]
        print(f"{pair['note']:12s} {exact or '-':>2} {rewrite or '-':>2}  {pair['exact']} / {pair['rewrite']}")
    for offset, mode in enumerate(("exact", "rewrite")):
        hits = sum(1 for r in ranks[offset::2] if r and r <= 5)
        print(f"{mode} hit@5: {hits}/{len(PAIRS)}")


def sqlite_baseline(*, hybrid=False):
    from app import knowledge, knowledge_index, knowledge_vectors, local_embeddings, notes

    owner = "benchmark"
    with TemporaryDirectory() as folder, patch.dict(os.environ, {
        "INSPIRATION_NOTES_DB_PATH": str(Path(folder) / "bench.sqlite3"),
        "INSPIRATION_KNOWLEDGE_MODEL": local_embeddings.NAME if hybrid else "off",
    }):
        with closing(notes._connect()) as db, db:
            knowledge_index.ensure(db)
            for key, item in NOTES.items():
                db.execute(
                    "INSERT INTO notes (id, title, content, created_at, updated_at, owner_id) VALUES (?,?,?,'1','1',?)",
                    (key, item["title"], item["body"], owner),
                )
                transcript = "\n".join(f"[00:00:{i:02}] {s}" for i, s in enumerate(item["captions"]))
                db.execute(
                    """INSERT INTO note_sources (note_id, owner_id, url, title, duration, transcript, kind, template_id)
                       VALUES (?,?,'https://example.invalid/',?,60,?,'captions','course')""",
                    (key, owner, item["title"], transcript),
                )
        if hybrid:
            start = perf_counter()
            encoder = local_embeddings.encoder()
            if not encoder:
                raise SystemExit("Install the semantic extra and verified BGE files before running --hybrid.")
            print(f"{local_embeddings.NAME} load: {(perf_counter() - start)*1000:.1f} ms")
        # Preserve fixture order so ties in bm25 are reproducible.
        start = perf_counter()
        knowledge_index.prepare(owner, list(NOTES))
        if hybrid:
            with closing(notes._connect()) as db:
                while knowledge_vectors._batch(db, owner, encoder):
                    pass
            elapsed = (perf_counter() - start) * 1000
            info = knowledge_vectors.progress(owner)
            if info["status"] != "ready":
                raise RuntimeError(info)
            print(f"FTS + vectors: {info['ready']} passages in {elapsed:.1f} ms")
        ranks, durations = [], []
        for pair, mode in QUERIES:
            start = perf_counter()
            result = knowledge.search(knowledge.Query(question=pair[mode]), owner)
            if result["mode"] != ("hybrid" if hybrid else "keyword"):
                raise RuntimeError("Unexpected retrieval mode")
            matches = result["results"]
            durations.append((perf_counter() - start) * 1000)
            ranks.append(rank(pair, ((p.note_id, p.kind, p.text) for p in matches)))
        return ranks, durations


if __name__ == "__main__":
    from statistics import median

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hybrid", action="store_true", help="Use the actual on-device BGE index and hybrid API")
    args = parser.parse_args()
    ranks, times = sqlite_baseline(hybrid=args.hybrid)
    print_report(ranks)
    print(f"{'Hybrid' if args.hybrid else 'FTS5'} median: {median(times):.2f} ms")
    if args.hybrid:
        hits = [sum(1 for r in ranks[i::2] if r and r <= 5) for i in (0, 1)]
        if hits[0] < 10 or hits[1] < 8:
            raise SystemExit("M1 hit@5 acceptance criteria failed")
