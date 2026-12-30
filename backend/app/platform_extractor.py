"""Run only the built-in single-video extractors, using our bounded public HTTP client."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
import io
import time

from yt_dlp import YoutubeDL
from yt_dlp.extractor.ixigua import IxiguaIE
from yt_dlp.extractor.tiktok import DouyinIE
from yt_dlp.extractor.xiaohongshu import XiaoHongShuIE
from yt_dlp.extractor.youtube import YoutubeIE
from yt_dlp.globals import plugin_dirs
from yt_dlp.networking.common import Request, Response
from yt_dlp.networking.exceptions import TransportError

from app import bilibili, media_http

# yt-dlp normally discovers plugins even with auto_init=False.
plugin_dirs.value = []
_EXTRACTORS = {"youtube": YoutubeIE, "douyin": DouyinIE, "xiaohongshu": XiaoHongShuIE, "ixigua": IxiguaIE}
_POOL = ThreadPoolExecutor(max_workers=3, thread_name_prefix="public-video")
_TIMEOUT = "平台视频信息读取超时，请稍后重试。"
_UNAVAILABLE = "未能读取公开视频信息，请检查链接，或导入本地文件。"
_RESTRICTED = "平台需要登录或限制访问，无法读取该视频，请选择其他公开链接或导入本地文件。"


class _Silent:
    def debug(self, *args, **kwargs):
        pass

    warning = error = debug


class _PublicClient(YoutubeDL):
    """Do not use yt-dlp's downloads, redirects, credential stores, JS or URL handlers."""

    def __init__(self, site: str):
        super().__init__({
            "quiet": True, "logger": _Silent(), "no_warnings": True, "noplaylist": True,
            "cachedir": False, "skip_download": True, "ignore_no_formats_error": True,
            "geo_bypass": False, "js_runtimes": {}, "remote_components": [], "extractor_retries": 0,
            "extractor_args": {"youtube": {
                "player_client": ["web"], "player_skip": ["js", "configs"],
                "skip": ["hls", "dash", "translated_subs"],
            }},
        }, auto_init=False)
        self.site = site
        self.requests_left = 8
        self.deadline = time.monotonic() + 24
        self.failed: bilibili.VideoError | None = None

    def urlopen(self, req):
        if isinstance(req, str):
            req = Request(req)
        self.requests_left -= 1
        remaining = self.deadline - time.monotonic()
        if (self.requests_left < 0 or remaining <= 0 or req.method not in ("GET", "POST")
                or (req.method == "POST" and self.site != "youtube")
                or (req.data is not None and (not isinstance(req.data, bytes) or len(req.data) > 256 * 1024))):
            raise TransportError(_UNAVAILABLE)
        try:
            data, content_type = asyncio.run(asyncio.wait_for(
                media_http.read(req.url, self.site, data=req.data, headers=req.headers), remaining,
            ))
        except TimeoutError:
            self.failed = bilibili.ConnectionFailure(_TIMEOUT)
            raise TransportError(_TIMEOUT) from None
        except bilibili.VideoError as exc:
            self.failed = exc
            raise TransportError(_UNAVAILABLE) from None
        return Response(io.BytesIO(data), req.url, headers={"Content-Type": content_type})


def _extract(url: str, site: str) -> dict:
    with _PublicClient(site) as client:
        try:
            return _EXTRACTORS[site](client).extract(url)
        except Exception as exc:
            if client.failed:
                raise client.failed from None
            reason = str(exc).lower()
            if any(word in reason for word in ("login", "cookie", "sign in", "private", "restricted")):
                raise bilibili.AccessRestricted(_RESTRICTED) from None
            raise bilibili.VideoError(_UNAVAILABLE) from None


async def extract(url: str, site: str) -> dict:
    try:
        async with asyncio.timeout(26):
            return await asyncio.get_running_loop().run_in_executor(_POOL, _extract, url, site)
    except TimeoutError:
        raise bilibili.ConnectionFailure(_TIMEOUT) from None
    except bilibili.VideoError:
        raise
    except Exception:
        raise bilibili.VideoError(_UNAVAILABLE) from None
