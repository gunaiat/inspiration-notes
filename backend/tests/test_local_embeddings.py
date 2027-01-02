"""Exercise optional model setup with tiny files, no network or native runtime."""

from hashlib import sha256
from io import BytesIO
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

from app import local_embeddings as bge
from benchmarks import vectors


@pytest.fixture
def folder(monkeypatch, tmp_path):
    path = tmp_path / "persistent"
    monkeypatch.setenv("INSPIRATION_KNOWLEDGE_MODEL_DIR", str(path))
    monkeypatch.setenv("INSPIRATION_KNOWLEDGE_MODEL", bge.NAME)
    monkeypatch.setattr(bge, "WEIGHTS", sha256(b"weights").hexdigest())
    monkeypatch.setattr(bge, "TOKENIZER", sha256(b"tokens").hexdigest())
    monkeypatch.setitem(vectors.MODELS, bge.NAME, (bge.REVISION, bge.WEIGHTS, bge.TOKENIZER))
    monkeypatch.setattr(vectors, "urlopen", lambda *a, **kw: pytest.fail("Unexpected network access"))
    monkeypatch.setitem(sys.modules, "onnxruntime", None)
    monkeypatch.setitem(sys.modules, "tokenizers", None)
    bge._load.cache_clear()
    yield path
    bge._load.cache_clear()


def test_legacy_directory_and_pinned_revision(monkeypatch):
    monkeypatch.delenv("INSPIRATION_KNOWLEDGE_MODEL_DIR", raising=False)
    assert bge.model_dir() == Path(__file__).resolve().parents[2] / "build" / "m0-models" / bge.NAME
    assert vectors.MODELS[bge.NAME] == (bge.REVISION, bge.WEIGHTS, bge.TOKENIZER)


def test_offline_status_and_retry(folder, monkeypatch):
    assert bge.encoder() is None
    assert bge.model_status() == "missing"
    assert bge.check_runtime() == "missing"
    with pytest.raises(SystemExit, match="Missing"):
        vectors.main([bge.NAME, "--verify-only"])
    assert not folder.exists()

    folder.mkdir()
    (folder / "model_quantized.onnx").write_bytes(b"weights")
    assert bge.model_status(retry=True) == "missing"
    tokenizer = folder / "tokenizer.json"
    tokenizer.write_bytes(b"broken")
    assert bge.model_status(retry=True) == "corrupt"
    tokenizer.write_bytes(b"tokens")
    vectors.main([bge.NAME, "--verify-only"])
    assert bge.model_status() == "corrupt"
    assert bge.model_status(retry=True) == "runtime_missing"

    def fail(*args, **kwargs):
        raise RuntimeError("Native runtime failed")

    runtime = SimpleNamespace(SessionOptions=SimpleNamespace, InferenceSession=fail)
    monkeypatch.setitem(sys.modules, "onnxruntime", runtime)
    tokenizer_api = SimpleNamespace(from_file=lambda path: SimpleNamespace(compile=lambda: path))
    monkeypatch.setitem(sys.modules, "tokenizers", SimpleNamespace(Tokenizer=tokenizer_api))
    assert bge.model_status(retry=True) == "runtime_error"
    runtime.InferenceSession = lambda path, options, providers: path
    encoder = bge.encoder(retry=True)
    assert bge.model_status() == "ready"
    assert bge.encoder() is encoder
    assert encoder.tokenizer == str(tokenizer)
    assert encoder.session == str(folder / "model_quantized.onnx")
    # This stub loads, but it cannot actually run an inference.
    assert bge.check_runtime() == "runtime_error"
    monkeypatch.setattr(bge.Encoder, "encode", lambda self, text, *, query: bytes(2048))
    assert bge.check_runtime() == "ready"
    tokenizer.write_bytes(b"broken")
    assert bge.model_status(retry=True) == "corrupt"
    monkeypatch.setenv("INSPIRATION_KNOWLEDGE_MODEL_DIR", str(folder / "uninstalled"))
    assert bge.model_status() == "missing"
    monkeypatch.setenv("INSPIRATION_KNOWLEDGE_MODEL", "off")
    assert bge.model_status() == "disabled"
    assert bge.encoder() is None


def test_download_is_repeatable_and_repair_replaces_only_verified_files(folder, monkeypatch):
    calls = []

    def download(url, timeout):
        assert f"/Xenova/{bge.NAME}/resolve/{bge.REVISION}/" in url
        calls.append(url.rsplit("/", 1)[-1])
        return BytesIO(b"weights" if url.endswith(".onnx") else b"tokens")

    monkeypatch.setattr(vectors, "urlopen", download)
    vectors.main([bge.NAME, "--download-only"])
    vectors.main([bge.NAME, "--download-only"])
    assert calls == ["model_quantized.onnx", "tokenizer.json"]
    assert bge.model_status() == "runtime_missing"
    weights = folder / "model_quantized.onnx"
    weights.write_bytes(b"old")
    with pytest.raises(SystemExit, match="SHA-256"):
        vectors.main([bge.NAME, "--download-only"])
    with pytest.raises(SystemExit, match="SHA-256"):
        vectors.main([bge.NAME, "--verify-only"])
    monkeypatch.setattr(vectors, "urlopen", lambda *a, **kw: BytesIO(b"truncated"))
    with pytest.raises(SystemExit, match="discarded"):
        vectors.main([bge.NAME, "--repair"])
    assert weights.read_bytes() == b"old"
    monkeypatch.setattr(vectors, "urlopen", download)
    vectors.main([bge.NAME, "--repair"])
    assert calls == ["model_quantized.onnx", "tokenizer.json", "model_quantized.onnx"]
    assert weights.read_bytes() == b"weights"
