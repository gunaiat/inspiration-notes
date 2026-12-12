"""Provider discovery and outbound network boundaries, with no real DNS or HTTP."""

import asyncio
import socket

import httpx
import pytest

from app import model_http


KEY = "fake-personal-key"
BASE = "https://models.example.com:8443/compatible-mode/v1"


@pytest.mark.parametrize(("raw", "expected"), [
    (" https://API.DEEPSEEK.COM:443/ ", "https://api.deepseek.com"),
    ("https://api.deepseek.com/models", "https://api.deepseek.com"),
    ("https://example.com/v1/chat/completions/", "https://example.com/v1"),
    (BASE + "/models/", BASE),
    ("https://[2606:4700:4700::1111]/v1", "https://[2606:4700:4700::1111]/v1"),
])
def test_normalize_public_https(monkeypatch, raw, expected):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **kw: pytest.fail("DNS during validation"))
    assert model_http.normalize_base(raw) == expected
    assert model_http.normalize_base(expected) == expected


@pytest.mark.parametrize("url", [
    "", "http://api.example.com/v1", "https:///v1", "https://user:pw@example.com",
    "https://@example.com", "https://example.com?#", "https://example.com/?token=" + KEY,
    "https://example.com/#fragment", "https://example.com/v1\\bad", "https://example.com/\nfoo",
    "https://example.com/%2e%2e", "https://example.com/../api", "https://example.com/models/models",
    "https://example.com:0", "https://example.com:65536", "https://[2606:4700:4700::1111]bad.example",
    "https://localhost", "https://other.localhost", "https://box.local", "https://169.254.169.254",
    "https://127.0.0.1", "https://127.1", "https://2130706433", "https://0x7f000001",
    "https://192.168.1.1", "https://10.0.0.1", "https://0.0.0.0", "https://100.100.100.200",
    "https://224.0.0.1", "https://[::1]", "https://[::ffff:127.0.0.1]", "https://[fd00::1]",
    "https://[fe80::1%25eth0]", "https://[64:ff9b::7f00:1]", "https://[2002:7f00:1::]",
])
def test_reject_ambiguous_or_nonpublic_urls(url):
    with pytest.raises(ValueError, match="HTTPS") as exc:
        model_http.normalize_base(url)
    assert KEY not in str(exc.value)


def mock_dns(monkeypatch, addresses):
    calls = []

    def resolve(host, port, *args, **kwargs):
        calls.append((host, port))
        if isinstance(addresses, Exception):
            raise addresses
        return [
            (socket.AF_INET6 if ":" in ip else socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port))
            for ip in addresses
        ]

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    return calls


def mock_transport(monkeypatch, result):
    requests = []

    def respond(request):
        requests.append(request)
        if isinstance(result, Exception):
            raise result
        return result

    def transport(**options):
        assert options.get("trust_env") is False
        assert options.get("verify", True) is True and not options.get("proxy")
        return httpx.MockTransport(respond)

    monkeypatch.setattr(httpx, "AsyncHTTPTransport", transport)
    return requests


@pytest.mark.parametrize("addresses", [
    [], ["127.0.0.1"], ["1.1.1.1", "10.0.0.2"], ["::ffff:127.0.0.1", "8.8.8.8"],
    ["fe80::1"], ["169.254.169.254"], ["100.64.0.5"], ["239.0.0.1"], ["168.63.129.16"],
    socket.gaierror(KEY), TimeoutError(KEY),
])
def test_reject_every_unsafe_dns_answer(monkeypatch, addresses):
    mock_dns(monkeypatch, addresses)
    requests = mock_transport(monkeypatch, httpx.Response(200))
    with pytest.raises(model_http.ProviderError) as exc:
        asyncio.run(model_http.list_models(BASE, KEY))
    assert not requests and KEY not in str(exc.value)


@pytest.mark.parametrize("prefix", ["", "/v1"])
@pytest.mark.parametrize("addresses", [["198.18.0.195", "2001:2::110"], ["2001:2::110"]])
def test_official_deepseek_accepts_local_proxy_dns_for_models_and_generation(monkeypatch, prefix, addresses):
    calls = mock_dns(monkeypatch, addresses)
    base = model_http.DEEPSEEK_BASE + prefix
    discovery = mock_transport(monkeypatch, httpx.Response(200, json={"data": [{"id": "deepseek-flash"}]}))
    assert asyncio.run(model_http.list_models(base, KEY)) == ["deepseek-flash"]
    generation = mock_transport(monkeypatch, httpx.Response(200))

    async def generate():
        async with model_http.request(base, KEY, {"model": "deepseek-flash"}):
            pass

    asyncio.run(generate())
    assert calls == [("api.deepseek.com", 443)] * 2
    for req, path in ((discovery[0], "/models"), (generation[0], "/chat/completions")):
        assert req.url.host == addresses[0] and req.url.path == prefix + path
        assert req.headers["Host"] == req.extensions["sni_hostname"] == "api.deepseek.com"


@pytest.mark.parametrize(("base", "addresses"), [
    (BASE, ["198.18.0.195", "2001:2::110"]),
    ("https://api.deepseek.com.example.org", ["198.18.0.195"]),
    ("https://api.deepseek.com:8443", ["198.18.0.195"]),
    ("https://api.deepseek.com/other", ["2001:2::110"]),
    (model_http.DEEPSEEK_BASE, ["198.18.0.195", "127.0.0.1"]),
    (model_http.DEEPSEEK_BASE, ["::1"]),
    (model_http.DEEPSEEK_BASE, ["10.0.0.1"]),
])
def test_proxy_exception_never_applies_to_custom_endpoints_or_private_dns(monkeypatch, base, addresses):
    mock_dns(monkeypatch, addresses)
    requests = mock_transport(monkeypatch, httpx.Response(200))
    with pytest.raises(model_http.ProviderError) as exc:
        asyncio.run(model_http.list_models(base, KEY))
    assert exc.value.code == "address" and not requests


@pytest.mark.parametrize("first", ["1.1.1.1", "2606:4700:4700::1111"])
def test_model_discovery_pins_ip_but_keeps_host_and_tls_name(monkeypatch, first):
    calls = mock_dns(monkeypatch, [first, "8.8.8.8"])
    data = [
        {"id": "deepseek-flash", "metadata": KEY}, {"id": "organization/model:tag"},
        {"id": "deepseek-flash"}, {"id": "模型-1"}, {"id": "leak-" + KEY},
        {"id": " "}, {"id": "x" * 201}, {"id": "x\ny"}, {"id": None}, None, {},
    ]
    requests = mock_transport(monkeypatch, httpx.Response(200, json={"object": "list", "data": data}))
    assert asyncio.run(model_http.list_models(BASE, KEY)) == [
        "deepseek-flash", "organization/model:tag", "模型-1",
    ]
    assert calls == [("models.example.com", 8443)]
    [request] = requests
    assert request.method == "GET" and not request.content
    assert request.url.host == first and request.url.port == 8443
    assert request.url.scheme == "https" and request.url.path == "/compatible-mode/v1/models"
    assert request.headers["Host"] == "models.example.com:8443"
    assert request.headers["Authorization"] == "Bearer " + KEY
    assert request.headers["Accept-Encoding"] == "identity"
    assert request.extensions["sni_hostname"] == "models.example.com"
    assert all(0 < v <= 20 for v in request.extensions["timeout"].values())


@pytest.mark.parametrize(("result", "message"), [
    (httpx.Response(302, headers={"location": "https://127.0.0.1/" + KEY}), "重定向"),
    (httpx.Response(401, content=KEY), "鉴权"),
    (httpx.Response(429, content=KEY), "受限"),
    (httpx.Response(503, content=KEY), "不可用"),
    (httpx.Response(200, content=KEY), "格式异常"),
    (httpx.Response(200, json={"error": KEY}), "格式异常"),
    (httpx.Response(200, json={"data": [{"id": KEY}]}), "未获取"),
    (httpx.Response(200, content=b"x" * (2 * 1024 * 1024 + 1)), "过大"),
    (httpx.Response(200, headers={"Content-Encoding": "br"}), "格式异常"),
    (httpx.ReadTimeout(KEY), "超时"),
    (httpx.ConnectError(KEY), "连接"),
])
def test_sanitized_discovery_failures_and_no_redirect(monkeypatch, result, message):
    mock_dns(monkeypatch, ["1.1.1.1"])
    requests = mock_transport(monkeypatch, result)
    with pytest.raises(model_http.ProviderError, match=message) as exc:
        asyncio.run(model_http.list_models(BASE, KEY))
    assert KEY not in str(exc.value)
    assert len(requests) == 1
