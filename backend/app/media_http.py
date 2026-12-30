"""Bounded HTTPS fetches for public platform APIs, caption tracks and media."""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import aclosing, asynccontextmanager
from ipaddress import ip_address
from pathlib import Path
import re
import socket
from urllib.parse import unquote, urlsplit

import httpx

from app import bilibili, model_http
from app.private_file import create_private_file

Progress = Callable[[int, int | None], Awaitable[None]]
MAX_BYTES = 256 * 1024 * 1024
DIRECT_EXTENSIONS = {"mp4", "m4a", "mov", "mkv", "avi", "webm", "wav", "mp3", "aac", "flac"}
_API_HOSTS = {
    "youtube": {"www.youtube.com", "youtube.com", "youtubei.googleapis.com"},
    "xiaohongshu": {"www.xiaohongshu.com", "xhslink.com"},
    "douyin": {"www.douyin.com", "v.douyin.com", "www.iesdouyin.com"},
    "ixigua": {"www.ixigua.com"},
}
_CDNS = {
    "youtube": ("googlevideo.com",),
    "xiaohongshu": ("xhscdn.com",),
    "douyin": ("douyinvod.com", "douyincdn.com", "douyin.com", "iesdouyin.com", "bytecdn.cn", "byteimg.com"),
    "ixigua": ("ixigua.com", "ixiguavideo.com", "pstatp.com", "bytedvod.com", "bytecdn.cn"),
}
_BAD_DIRECT = "仅支持无账号、查询参数或片段的公网 HTTPS 音视频直链。"
_NETWORK = "暂时无法连接视频服务，请检查网络后重试。"
_TOO_BIG = "音视频文件超过 256 MiB，请改用较小的本地文件。"
_BAD_ADDRESS = "平台未提供可安全读取的公开地址。"
_INVALID = "无法完整读取音视频，请重新解析或导入本地文件。"
_UNSAFE = re.compile(r"[\s\x00-\x1f\x7f\\#]")
_USER_AGENT = "InspirationNotes/0.1"


def _url(url: str) -> httpx.URL:
    if not isinstance(url, str) or len(url) > 16384 or _UNSAFE.search(url):
        raise ValueError
    parts = urlsplit(url)
    host = parts.hostname
    if (parts.scheme != "https" or not host or parts.netloc.lower() not in {host, f"{host}:443"}
            or len(host) > 253 or not model_http._DOMAIN.fullmatch(host)
            or host.endswith((".internal", ".local", ".localhost", ".home.arpa"))):
        raise ValueError
    target = httpx.URL(url)
    if target.raw_host.decode("ascii") != host:
        raise ValueError
    return target


def validate_direct(url: str) -> str:
    try:
        target = _url(url)
        path = unquote(urlsplit(url).path, errors="strict")
        name, _, extension = path.rsplit("/", 1)[-1].rpartition(".")
        if ("?" in url or len(url) > 2048 or re.search(r"[\x00-\x1f\x7f%?#\\]", path)
                or any(part in (".", "..") for part in path.split("/"))
                or not name or extension.lower() not in DIRECT_EXTENSIONS):
            raise ValueError
        return str(target)
    except (ValueError, httpx.InvalidURL, UnicodeError):
        raise ValueError(_BAD_DIRECT) from None


def media_platform(url: str) -> str | None:
    try:
        target = _url(url)
    except (ValueError, httpx.InvalidURL, UnicodeError):
        return None
    for site, suffixes in _CDNS.items():
        if any(target.host == s or target.host.endswith("." + s) for s in suffixes):
            return site
    return None


async def _pin(target: httpx.URL, *, trusted: bool) -> httpx.URL:
    answers = await asyncio.wait_for(
        asyncio.get_running_loop().getaddrinfo(
            target.host, 443, type=socket.SOCK_STREAM, family=socket.AF_INET if trusted else socket.AF_UNSPEC,
        ), timeout=5,
    )
    ips = [ip_address(a[4][0]) for a in answers]
    # Only the fixed platform hosts/CDNs can use synthetic local DNS mappings.
    # Untrusted user-supplied direct links require public answers exclusively.
    if not ips or not all(
        model_http._public(ip) or (trusted and any(ip in network for network in model_http._PROXY_RANGES))
        for ip in ips
    ):
        raise bilibili.VideoError(_BAD_ADDRESS if trusted else _BAD_DIRECT)
    return target.copy_with(host=str(ips[0]))


@asynccontextmanager
async def _open(
    url: str, site: str | None, *, media: bool = False, data: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> AsyncIterator[httpx.Response]:
    """No redirects, cookies, proxies, auth headers, DNS re-resolution or URL logs."""
    try:
        target = _url(url)
        if site is None:
            validate_direct(url)
        elif media:
            if media_platform(url) != site:
                raise bilibili.VideoError(_BAD_ADDRESS)
        elif target.host not in _API_HOSTS[site]:
            raise bilibili.VideoError(_BAD_ADDRESS)
        pin = await _pin(target, trusted=bool(site))
        allowed = {"accept", "accept-language", "content-type", "user-agent", "x-youtube-client-name",
                   "x-youtube-client-version"}
        extra = {k.lower(): v for k, v in (headers or {}).items() if k.lower() in allowed}
        extra.setdefault("user-agent", _USER_AGENT)
        host = target.raw_host.decode("ascii")
        req = httpx.Request(
            "POST" if data is not None else "GET", pin, content=data,
            headers={**extra, "host": host, "accept-encoding": "identity"},
            extensions={"sni_hostname": host, "timeout": httpx.Timeout(25 if media else 10, connect=6).as_dict()},
        )
        async with httpx.AsyncHTTPTransport(trust_env=False) as transport:
            async with aclosing(await transport.handle_async_request(req)) as response:
                if response.headers.get("content-encoding", "identity").lower() != "identity":
                    raise bilibili.VideoError(_INVALID)
                yield response
    except (OSError, httpx.HTTPError, TimeoutError):
        raise bilibili.ConnectionFailure(_NETWORK) from None
    except (ValueError, UnicodeError, httpx.InvalidURL):
        raise bilibili.VideoError(_BAD_ADDRESS) from None


def check_status(status: int) -> None:
    if status == 429:
        raise bilibili.AccessRestricted("平台暂时限制访问，请稍后再试。")
    if status in {401, 403, 451}:
        raise bilibili.AccessRestricted("该视频需要登录或平台限制访问，请选择其他公开链接或导入本地文件。")
    if 300 <= status < 400:
        raise bilibili.VideoError("链接需要跳转，请使用公开内容的完整链接。")
    if status != 200:
        raise bilibili.VideoError("未找到可读取的公开内容，请检查链接。")


async def redirect(url: str, site: str) -> str:
    async with _open(url, site) as response:
        if response.has_redirect_location:
            return response.headers["location"]
        check_status(response.status_code)
        raise bilibili.VideoError("无法解析分享短链接，请粘贴完整的视频地址。")


async def read(
    url: str, site: str, *, data: bytes | None = None, headers: dict[str, str] | None = None,
) -> tuple[bytes, str]:
    """Fetch metadata or a caption track, never the video or a plugin-selected file."""
    async with _open(url, site, data=data, headers=headers) as response:
        check_status(response.status_code)
        content_type = response.headers.get("content-type", "")
        if content_type.lower().startswith(("audio/", "video/", "image/")):
            raise bilibili.VideoError(_BAD_ADDRESS)
        body = bytearray()
        async for chunk in response.aiter_bytes():
            if len(body) + len(chunk) > 8 * 1024 * 1024:
                raise bilibili.VideoError("平台返回的信息过大，无法读取。")
            body.extend(chunk)
        return bytes(body), content_type


async def _download(url: str, path: Path, site: str | None, on_progress: Progress | None) -> None:
    try:
        async with asyncio.timeout(300), _open(url, site, media=True) as response:
            check_status(response.status_code)
            content_type = response.headers.get("content-type", "").split(";")[0].strip().lower()
            if ("content-range" in response.headers or
                    (content_type and not content_type.startswith(("audio/", "video/")) and
                     content_type not in ("application/octet-stream", "binary/octet-stream", "application/mp4"))):
                raise bilibili.VideoError(_INVALID)
            length = response.headers.get("content-length")
            total = int(length) if length is not None else None
            if total is not None and total > MAX_BYTES:
                raise bilibili.VideoError(_TOO_BIG)
            downloaded = 0
            create_private_file(path, b"")
            with path.open("wb") as out:
                async for chunk in response.aiter_bytes(128 * 1024):
                    downloaded += len(chunk)
                    if downloaded > MAX_BYTES:
                        raise bilibili.VideoError(_TOO_BIG)
                    out.write(chunk)
                    if on_progress:
                        await on_progress(downloaded, total)
            if not downloaded or (total is not None and downloaded != total):
                raise bilibili.VideoError(_INVALID)
    except TimeoutError:
        raise bilibili.ConnectionFailure("音视频下载超时，请检查网络后重试。") from None


async def download(audio_url: str, destination: Path, on_progress: Progress | None = None) -> None:
    site = media_platform(audio_url)
    if not site:
        raise bilibili.VideoError(_BAD_ADDRESS)
    await _download(audio_url, destination, site, on_progress)


async def download_direct(url: str, destination: Path, on_progress: Progress | None = None) -> None:
    try:
        url = validate_direct(url)
    except ValueError:
        raise bilibili.VideoError(_BAD_DIRECT) from None
    await _download(url, destination, None, on_progress)
