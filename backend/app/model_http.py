"""OpenAI-compatible requests to user-selected, public HTTPS services."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import aclosing, asynccontextmanager
from ipaddress import IPv4Address, IPv6Address, ip_address, ip_network
import json
import re
import socket
from urllib.parse import urlsplit

import httpx


DEEPSEEK_BASE = "https://api.deepseek.com"
_DEEPSEEK_BASES = (DEEPSEEK_BASE, DEEPSEEK_BASE + "/v1")
# Some local DNS proxies assign synthetic addresses in these benchmark ranges.
_PROXY_RANGES = (ip_network("198.18.0.0/15"), ip_network("2001:2::/48"))
_BAD_URL = "请填写公网 HTTPS 接口地址，不要包含账号、密码、查询参数或片段。"
_INVALID = "模型服务返回的数据格式异常，请检查接口地址和兼容性。"
_DOMAIN = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}")
_MAX_LIST_BYTES = 2 * 1024 * 1024
_UNICAST_V6 = ip_network("2000::/3")
_SPECIAL = tuple(map(ip_network, (
    "168.63.129.16/32", "192.0.0.0/24", "192.88.99.0/24", "2002::/16", "3fff::/20",
)))


class ProviderError(Exception):
    """Safe to show to the caller. Never include URLs, credentials or upstream messages."""

    def __init__(self, message: str, code: str = "invalid"):
        super().__init__(message)
        self.code = code


def _public(ip: IPv4Address | IPv6Address) -> bool:
    # Also exclude multicast, IPv4 translation/tunneling and special ranges on Python 3.11.
    return (
        ip.is_global and not ip.is_multicast and not ip.is_reserved
        and (ip.version == 4 or ip in _UNICAST_V6)
        and not any(ip in network for network in _SPECIAL)
    )


def normalize_base(value: str) -> str:
    """Validate without DNS, and accept a pasted endpoint as a base."""
    if not isinstance(value, str) or len(value) > 2048:
        raise ValueError(_BAD_URL)
    value = value.strip()
    if re.search(r"[\s\x00-\x1f\x7f\\?#%]", value):
        raise ValueError(_BAD_URL)
    try:
        parts = urlsplit(value)
        host, port = parts.hostname, parts.port
    except ValueError:
        raise ValueError(_BAD_URL) from None
    if parts.scheme != "https" or not host or port == 0:
        raise ValueError(_BAD_URL)
    raw_host = f"[{host}]" if ":" in host else host
    if parts.netloc.lower() != raw_host + (f":{port}" if port else ""):
        raise ValueError(_BAD_URL)
    try:
        ip = ip_address(host)
    except ValueError:
        if (len(host) > 253 or not _DOMAIN.fullmatch(host)
                or host.endswith((".localhost", ".local", ".internal", ".home.arpa"))):
            raise ValueError(_BAD_URL) from None
    else:
        if not _public(ip):
            raise ValueError(_BAD_URL)
        host = f"[{ip}]" if ip.version == 6 else str(ip)
    authority = host if port in (None, 443) else f"{host}:{port}"
    path = parts.path.rstrip("/")
    if not re.fullmatch(r"(?:/[A-Za-z0-9_.~+-]+)*", path) or any(p in (".", "..") for p in path.split("/")):
        raise ValueError(_BAD_URL)
    endpoints = ("/chat/completions", "/audio/transcriptions", "/models")
    for endpoint in endpoints:
        if path.endswith(endpoint):
            path = path.removesuffix(endpoint)
            if path.endswith(endpoints):
                raise ValueError(_BAD_URL)
            break
    return f"https://{authority}{path}"


def valid_model_id(value: object) -> bool:
    return (
        isinstance(value, str) and 0 < len(value) <= 200
        and value.isprintable() and not any(c.isspace() for c in value)
    )


async def _pinned_url(url: httpx.URL) -> httpx.URL:
    # Connect to the validated address itself. A second hostname lookup could resolve differently.
    answers = await asyncio.wait_for(
        asyncio.get_running_loop().getaddrinfo(url.host, url.port or 443, type=socket.SOCK_STREAM),
        timeout=5,
    )
    addresses = [ip_address(answer[4][0]) for answer in answers]
    # Only the fixed DeepSeek API endpoints can use proxy mappings. Preserve TLS
    # validation against the original name and never accept a mixed private answer.
    official = str(url) in {
        base + path for base in _DEEPSEEK_BASES for path in ("/models", "/chat/completions")
    }
    if not addresses or not all(
        _public(ip) or (official and any(ip in network for network in _PROXY_RANGES)) for ip in addresses
    ):
        raise ProviderError("模型接口必须解析到公网地址。", "address")
    return url.copy_with(host=str(addresses[0]))


def _service_error(status: int) -> ProviderError:
    if status in (401, 403):
        return ProviderError("模型服务鉴权失败，请检查 API Key 和模型权限。", "auth")
    if status in (402, 429):
        return ProviderError("模型服务请求受限，请检查可用额度或稍后重试。", "quota")
    if status in (400, 413, 422):
        return ProviderError("模型服务未接受请求，请检查模型配置或缩短原文后重试。", "endpoint")
    if status == 404 or 300 <= status < 400:
        return ProviderError("请检查接口地址，确认服务支持 OpenAI 兼容接口且无需重定向。", "endpoint")
    return ProviderError("模型服务暂时不可用，请稍后重试。", "unavailable")


@asynccontextmanager
async def request(
    base_url: str, api_key: str, payload: dict | None = None, *, audio: tuple[str, bytes] | None = None,
) -> AsyncIterator[httpx.Response]:
    """Use one direct transport, without redirects, proxies, cookies or client URL logging."""
    try:
        base = normalize_base(base_url)
    except ValueError:
        raise ProviderError(_BAD_URL, "address") from None
    if not isinstance(api_key, str) or not re.fullmatch(r"[!-~]+", api_key) or api_key in base:
        raise ProviderError("请检查 API Key 和接口地址。")
    chat = payload is not None
    if audio is not None and chat:
        raise ValueError("Choose one request type")
    if chat and base in _DEEPSEEK_BASES:
        # DeepSeek enables reasoning by default. Reserve the output budget for the notes.
        payload = {**payload, "thinking": {"type": "disabled"}}
    endpoint = "/audio/transcriptions" if audio is not None else "/chat/completions" if chat else "/models"
    url = httpx.URL(base + endpoint)
    timeout = 120 if audio is not None else 60 if chat else 12
    try:
        target = await _pinned_url(url)
        options = {"json": payload}
        if audio is not None:
            model, data = audio
            options = {
                "data": {"model": model, "response_format": "verbose_json", "timestamp_granularities[]": "segment"},
                "files": {"file": ("audio.mp3", data, "audio/mpeg")},
            }
        req = httpx.Request(
            "POST" if chat or audio is not None else "GET", target, **options,
            headers={
                "Host": url.netloc.decode("ascii"),
                "Authorization": f"Bearer {api_key}",
                "Accept": "text/event-stream" if chat else "application/json",
                "Accept-Encoding": "identity",
            },
            extensions={
                "sni_hostname": url.raw_host.decode("ascii"),
                "timeout": httpx.Timeout(timeout, connect=8).as_dict(),
            },
        )
        async with httpx.AsyncHTTPTransport(trust_env=False) as transport:
            response = await asyncio.wait_for(transport.handle_async_request(req), timeout=timeout)
            async with aclosing(response):
                if response.status_code != 200:
                    raise _service_error(response.status_code)
                if response.headers.get("content-encoding", "identity").lower() != "identity":
                    raise ProviderError(_INVALID)
                yield response
    except (TimeoutError, httpx.TimeoutException):
        raise ProviderError("模型服务请求超时，请稍后重试。", "timeout") from None
    except (OSError, httpx.HTTPError):
        raise ProviderError("无法连接模型服务，请检查接口地址和网络。", "network") from None
    except (ValueError, RecursionError):
        raise ProviderError(_INVALID) from None


async def list_models(base_url: str, api_key: str) -> list[str]:
    """Return unique, usable IDs in provider order, without forwarding other metadata."""
    body = bytearray()
    try:
        async with asyncio.timeout(20), request(base_url, api_key) as response:
            async for block in response.aiter_bytes():
                if len(body) + len(block) > _MAX_LIST_BYTES:
                    raise ProviderError("模型列表过大，请检查接口地址。")
                body.extend(block)
            result = json.loads(body.decode("utf-8"))
    except TimeoutError:
        raise ProviderError("获取模型列表超时，请稍后重试。", "timeout") from None
    if not isinstance(result, dict) or not isinstance(result.get("data"), list) or "error" in result:
        raise ProviderError(_INVALID)
    models = {}
    for item in result["data"]:
        if isinstance(item, dict) and valid_model_id(item.get("id")) and api_key not in item["id"]:
            models[item["id"]] = None
    if not models:
        raise ProviderError("未获取到可用模型，请检查接口地址和模型权限。", "empty")
    return list(models)
