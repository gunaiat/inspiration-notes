"""Install or verify pinned local models, or benchmark them on synthetic passages only."""

import argparse
from pathlib import Path
from shutil import copyfileobj
from statistics import median
import sys
from tempfile import TemporaryDirectory
from time import perf_counter
from urllib.request import urlopen

from app import local_embeddings as bge

# Xenova ONNX exports on ModelScope. Check both files before parsing them.
MODELS = {
    bge.NAME: (bge.REVISION, bge.WEIGHTS, bge.TOKENIZER),
    "multilingual-e5-small": (
        "a68f91cc31363a52c34be8cd041f2cdb10c44017",
        "f80102d3f2a1229f387d3c81909990d8945513e347b0eab049f7de3c6f98c193",
        "0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39",
    ),
}


def model_files(name, download, *, repair=False):
    folder = bge.model_dir() if name == bge.NAME else bge.MODEL_DIR.parent / name
    revision, weights, tokenizer = MODELS[name]
    for relative, expected in [("onnx/model_quantized.onnx", weights), ("tokenizer.json", tokenizer)]:
        path = folder / Path(relative).name
        try:
            bge.verify_file(path, expected)
            continue
        except FileNotFoundError:
            if not (download or repair):
                raise SystemExit(f"Missing {path}. Use --download-only to install the public model.")
        except bge.InvalidModelFile as exc:
            if not repair or path.is_dir():
                raise SystemExit(f"{exc}. Check the file before using --repair.")
        folder.mkdir(parents=True, exist_ok=True)
        url = f"https://modelscope.cn/models/Xenova/{name}/resolve/{revision}/{relative}"
        with TemporaryDirectory(dir=folder) as tmp:
            part = Path(tmp) / path.name
            with urlopen(url, timeout=120) as response, part.open("xb") as output:
                copyfileobj(response, output)
            try:
                bge.verify_file(part, expected)
            except bge.InvalidModelFile as exc:
                raise SystemExit(f"{exc}. Download discarded.") from exc
            part.replace(path)
    return folder


def peak_mib():
    if sys.platform == "win32":
        import psutil
        return psutil.Process().memory_info().peak_wset / 2**20
    import resource
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (2**20 if sys.platform == "darwin" else 1024)


def benchmark(name, folder):
    import numpy as np
    import onnxruntime as ort
    from tokenizers import Tokenizer

    from .retrieval import NOTES, QUERIES, print_report, rank

    start = perf_counter()
    tokenizer = Tokenizer.from_file(str(folder / "tokenizer.json")).compile()
    options = ort.SessionOptions()
    options.intra_op_num_threads = 1
    session = ort.InferenceSession(str(folder / "model_quantized.onnx"), options, providers=["CPUExecutionProvider"])
    e5 = name == "multilingual-e5-small"
    query_prefix = "query: " if e5 else "为这个句子生成表示以用于检索相关文章："
    passage_prefix = "passage: " if e5 else ""
    loaded = perf_counter()

    def encode(text):
        tokens = tokenizer.encode(text)
        inputs = {key: np.array([values], dtype=np.int64) for key, values in (
            ("input_ids", tokens.ids), ("attention_mask", tokens.attention_mask), ("token_type_ids", tokens.type_ids),
        )}
        hidden = session.run(["last_hidden_state"], inputs)[0][0]
        vector = hidden[np.asarray(tokens.attention_mask, dtype=bool)].mean(axis=0) if e5 else hidden[0]
        return vector / np.linalg.norm(vector)

    # Each short body or caption is one indexed passage. Use the title only for the body as FTS5 does.
    passages = []
    for key, item in NOTES.items():
        passages.append((key, "note", item["body"]))
        passages.extend((key, "transcript", text) for text in item["captions"])
    matrix = np.stack([encode(passage_prefix + (NOTES[key]["title"] + " " if kind == "note" else "") + text)
                       for key, kind, text in passages])
    indexed = perf_counter()
    durations = []
    ranks = []
    for pair, mode in QUERIES:
        before = perf_counter()
        scores = matrix @ encode(query_prefix + pair[mode])
        order = np.argsort(-scores, kind="stable")
        # Mirror the API's first-pass preference for one hit per note.
        first = {}
        for i in order:
            first.setdefault(passages[i][0], i)
        picks = list(first.values()) + [i for i in order if first[passages[i][0]] != i]
        durations.append((perf_counter() - before) * 1000)
        ranks.append(rank(pair, (passages[i] for i in picks[:24])))
    print_report(ranks)
    print(f"{name}: {matrix.shape[0]} x {matrix.shape[1]}, load {(loaded - start)*1000:.0f} ms, "
          f"index {(indexed - loaded)*1000:.0f} ms, median {median(durations):.2f} ms, "
          f"peak {peak_mib():.1f} MiB, vector data {matrix.nbytes / 1024:.0f} KiB")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", choices=MODELS)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--download", action="store_true", help="Fetch missing files from ModelScope and benchmark")
    mode.add_argument("--download-only", action="store_true", help="Install missing files and verify without benchmarking")
    mode.add_argument("--verify-only", action="store_true", help="Check both local SHA-256 digests offline")
    mode.add_argument("--repair", action="store_true", help="Download missing or damaged files and replace after verification")
    args = parser.parse_args(argv)
    folder = model_files(args.model, args.download or args.download_only, repair=args.repair)
    if args.download_only or args.verify_only or args.repair:
        print(f"Verified {args.model} @ {MODELS[args.model][0]} in {folder}")
    else:
        benchmark(args.model, folder)


if __name__ == "__main__":
    main()
