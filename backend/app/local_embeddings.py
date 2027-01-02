"""Offline, CPU-only BGE encoder. Loading a model never downloads files."""

from functools import lru_cache
from hashlib import file_digest
import os
from pathlib import Path
from threading import Lock

NAME = "bge-small-zh-v1.5"
DIMENSION = 512
REVISION = "08d7186b7de51be7c12444137221ad96825593d6"
INDEX_VERSION = REVISION + ":windows-v1"
WEIGHTS = "15b717c382bcb518ba457b93ea6850ede7f4f1cd8937454aa06972366cd19bcc"
TOKENIZER = "48cea5d44424912a6fd1ea647bf4fe50b55ab8b1e5879c3275f80e339e8fae26"
MODEL_DIR = Path(__file__).resolve().parents[2] / "build" / "m0-models" / NAME
_lock = Lock()


def _windows(length: int):
    """Balanced spans inside CLS/SEP, with context on both sides of a split."""
    if length <= 512:
        yield 1, length - 1
        return
    body = length - 2
    count = (body + 477) // 478
    for i in range(count):
        yield 1 + max(0, i * body // count - 16), 1 + min(body, (i + 1) * body // count + 16)


class Encoder:
    def __init__(self):
        import onnxruntime as ort
        from tokenizers import Tokenizer

        weights = MODEL_DIR / "model_quantized.onnx"
        tokenizer = MODEL_DIR / "tokenizer.json"
        for path, expected in ((weights, WEIGHTS), (tokenizer, TOKENIZER)):
            with path.open("rb") as source:
                if file_digest(source, "sha256").hexdigest() != expected:
                    raise ValueError("Unexpected local model revision")
        self.tokenizer = Tokenizer.from_file(str(tokenizer)).compile()
        options = ort.SessionOptions()
        options.intra_op_num_threads = 1
        self.session = ort.InferenceSession(str(weights), options, providers=["CPUExecutionProvider"])

    def encode(self, text: str, *, query: bool = False) -> bytes:
        import numpy as np

        prefix = "为这个句子生成表示以用于检索相关文章：" if query else ""
        tokens = self.tokenizer.encode(prefix + text)
        # Never lose the end of a passage because its heading is long.
        fields = {"input_ids": tokens.ids, "attention_mask": tokens.attention_mask, "token_type_ids": tokens.type_ids}
        vectors = []
        for start, end in _windows(len(fields["input_ids"])):
            inputs = {key: np.array([values[:1] + values[start:end] + values[-1:]], dtype=np.int64)
                      for key, values in fields.items()}
            vectors.append(self.session.run(["last_hidden_state"], inputs)[0][0, 0])
        cls = np.mean(vectors, axis=0)
        norm = np.linalg.norm(cls)
        if cls.shape != (DIMENSION,) or not np.isfinite(norm) or norm == 0:
            raise ValueError("Invalid local embedding")
        return (cls / norm).astype("<f4").tobytes()


@lru_cache(maxsize=1)
def _load() -> Encoder | None:
    try:
        return Encoder()
    except Exception:
        # Missing optional dependencies, invalid model files or unavailable native runtime.
        return None


def encoder(*, retry: bool = False) -> Encoder | None:
    if os.environ.get("INSPIRATION_KNOWLEDGE_MODEL", NAME) != NAME:
        return None
    with _lock:
        if retry and _load() is None:
            _load.cache_clear()
        return _load()
