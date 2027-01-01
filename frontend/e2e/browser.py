"""Run the production web build against an isolated FastAPI instance and synthetic providers."""

import os
from pathlib import Path
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic, sleep

from fastapi.staticfiles import StaticFiles
import uvicorn

FRONTEND = Path(__file__).resolve().parents[1]
URL = "https://www.bilibili.com/video/BV1xx411c7mD/"
TITLE = "版本管理公开课"
CAPTIONS = "[00:00:01] 如何处理已经推送的错误提交。\n[00:00:08] git revert 会生成新的提交。"


def offline(event, args):
    # Fail closed if a new provider call bypasses a fixture.
    if event == "socket.getaddrinfo" and args[0] not in ("127.0.0.1", "::1", "localhost"):
        raise RuntimeError("External DNS disabled in browser tests")
    if event == "socket.connect" and isinstance(args[1], tuple) and args[1][0] not in ("127.0.0.1", "::1"):
        raise RuntimeError("Outbound connections disabled in browser tests")


def application(folder):
    os.environ.update(INSPIRATION_NOTES_DB_PATH=str(folder / "notes.sqlite3"),
                      INSPIRATION_AUTH_SECRET="offline-test", INSPIRATION_COOKIE_SECURE="false",
                      INSPIRATION_AI_MODEL="offline-writer", DASHSCOPE_API_KEY="offline-test")
    sys.path.insert(0, str(FRONTEND.parent / "backend"))
    from app.main import app
    from app import auth, bailian, bilibili

    def deliver(email, code):
        (folder / "mailbox").write_text(code, encoding="ascii")

    async def metadata(url):
        return bilibili.Metadata(TITLE, "示例教师", "", (bilibili.Part(1, TITLE, 15, URL),)), 1

    async def inspect(url, *, ranges, preferred_only):
        result = bilibili.Inspection()
        result.add(bilibili.CaptionTrack("1234567890abcdef", "中文", False, CAPTIONS), 0, 15, ranges)
        return result

    async def resolve(url):
        assert url == URL
        return bilibili.Video(TITLE, URL, 15, transcript=CAPTIONS)

    async def stream(*, text, **kwargs):
        assert "git revert" in text
        yield {"type": "delta", "text": "# 撤销已推送的提交\n\n## 安全回退\n\n使用 git revert 保留历史。"}
        yield {"type": "done", "usage": {"prompt_tokens": 16, "completion_tokens": 8, "total_tokens": 24}}

    auth._send_code = deliver
    bilibili.metadata = metadata
    bilibili.inspect_sources = inspect
    bilibili.resolve = resolve
    bailian.stream = stream
    app.mount("/", StaticFiles(directory=FRONTEND / "dist", html=True))
    return app


def run(folder):
    sys.addaudithook(offline)
    server = uvicorn.Server(uvicorn.Config(application(folder), log_level="warning", proxy_headers=False))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        origin = f"http://127.0.0.1:{sock.getsockname()[1]}"
        worker = Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        worker.start()
        try:
            deadline = monotonic() + 15
            while not server.started:
                if not worker.is_alive() or monotonic() > deadline:
                    raise RuntimeError("Test server failed to start")
                sleep(0.05)
            subprocess.run(["node", FRONTEND / "e2e/note-flow.mjs", origin, folder / "mailbox"],
                           check=True, timeout=90)
        finally:
            server.should_exit = True
            worker.join(timeout=10)


if __name__ == "__main__":
    with TemporaryDirectory() as directory:
        run(Path(directory))
