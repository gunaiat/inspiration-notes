"""Offline, CPU-only BGE encoder. Loading a model never downloads files."""

from functools import lru_cache
from hashlib import file_digest
import os
from pathlib import Path
from threading import Lock
from typing import Literal

NAME = "bge-small-zh-v1.5"
DIMENSION = 512
REVISION = "08d7186b7de51be7c12444137221ad96825593d6"
INDEX_VERSION = REVISION + ":windows-v1"
WEIGHTS = "15b717c382bcb518ba457b93ea6850ede7f4f1cd8937454aa06972366cd19bcc"
TOKENIZER = "48cea5d44424912a6fd1ea647bf4fe50b55ab8b1e5879c3275f80e339e8fae26"
MODEL_DIR = Path(__file__).resolve().parents[2] / "build" / "m0-models" / NAME
ModelStatus = Literal["ready", "missing", "corrupt", "runtime_missing", "runtime_error", "disabled"]
_lock = Lock()


def model_dir() -> Path:
    return Path(os.environ.get("INSPIRATION_KNOWLEDGE_MODEL_DIR") or MODEL_DIR)


class InvalidModelFile(ValueError):
    pass


def verify_file(path: Path, expected: str) -> None:
    if path.is_dir():
        raise InvalidModelFile(f"Expected a model file at {path}")
    with path.open("rb") as source:
        if file_digest(source, "sha256").hexdigest() != expected:
            raise InvalidModelFile(f"SHA-256 mismatch for {path}")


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
    def __init__(self, folder: Path | None = None):
        folder = folder or model_dir()
        weights = folder / "model_quantized.onnx"
        tokenizer = folder / "tokenizer.json"
        verify_file(weights, WEIGHTS)
        verify_file(tokenizer, TOKENIZER)

        import onnxruntime as ort
        from tokenizers import Tokenizer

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
def _load(folder: Path) -> tuple[Encoder | None, ModelStatus]:
    try:
        return Encoder(folder), "ready"
    except FileNotFoundError:
        return None, "missing"
    except InvalidModelFile:
        return None, "corrupt"
    except ModuleNotFoundError:
        return None, "runtime_missing"
    except Exception:
        # Keep native loader errors and local paths out of the public API.
        return None, "runtime_error"


def _state(*, retry: bool) -> tuple[Encoder | None, ModelStatus]:
    if os.environ.get("INSPIRATION_KNOWLEDGE_MODEL", NAME) != NAME:
        return None, "disabled"
    with _lock:
        if retry:
            _load.cache_clear()
        return _load(model_dir())


def encoder(*, retry: bool = False) -> Encoder | None:
    return _state(retry=retry)[0]


def model_status(*, retry: bool = False) -> ModelStatus:
    return _state(retry=retry)[1]


def check_runtime() -> ModelStatus:
    """Deployment probe. Include a real inference without reading any note data."""
    instance, status = _state(retry=True)
    if instance is not None:
        try:
            instance.encode("本地语义检索自检", query=True)
        except Exception:
            return "runtime_error"
    return status


if __name__ == "__main__":
    status = check_runtime()
    print(status)
    raise SystemExit(0 if status == "ready" else 1)
