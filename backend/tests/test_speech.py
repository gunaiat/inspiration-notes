"""Offline audio processing and ASR protocol tests, using a generated DASH-like track."""

import asyncio
from array import array
import base64
from functools import partial
import json
import subprocess
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, MagicMock, call

import httpx
import imageio_ffmpeg
import pytest

from app import speech


URL = "https://upos-sz-mirrorhw.bilivideo.com/audio.m4s?signature=private-signature"
KEY = "fake-api-key"


@pytest.fixture(scope="module")
def audio():
    command = [
        imageio_ffmpeg.get_ffmpeg_exe(), "-nostdin", "-v", "error", "-f", "lavfi",
        "-i", "sine=frequency=440:duration=5", "-c:a", "aac", "-movflags", "frag_keyframe+empty_moov",
        "-f", "mp4", "pipe:1",
    ]
    return subprocess.check_output(command, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


@pytest.fixture(autouse=True)
def cleanup(monkeypatch, tmp_path):
    monkeypatch.setattr(speech, "TemporaryDirectory", partial(TemporaryDirectory, dir=tmp_path))
    yield
    assert not list(tmp_path.iterdir())


def result(text, reason="stop"):
    return httpx.Response(200, json={"choices": [{"finish_reason": reason, "message": {"content": text}}]})


def mock_service(monkeypatch, *responses):
    calls = []

    def respond(request):
        calls.append(request)
        response = responses[len(calls) - 1]
        if isinstance(response, Exception):
            raise response
        return response

    def transport(*, trust_env):
        assert not trust_env
        return httpx.MockTransport(respond)

    monkeypatch.setattr(httpx, "AsyncHTTPTransport", transport)
    return calls


async def transcribe(url=URL, progress=None, **options):
    async def report(current, total):
        if progress is not None:
            progress.append((current, total))

    return await speech.transcribe(url, api_key=KEY, on_progress=report, **options)


def sentence(start_ms, text):
    return {"begin_time": start_ms, "end_time": start_ms + 250, "text": text, "sentence_end": True,
            "speaker_id": 1, "words": [{"text": "未保留的词级数据"}]}


def timed(*sentences):
    return httpx.Response(200, json={"output": {"sentences": list(sentences)}})


def test_disjoint_clips_send_only_requested_audio_and_use_source_offsets(monkeypatch):
    # Each second of this fragmented MP4 has a different frequency. Decode the actual
    # submitted MP3s to verify the chosen intervals, not just their labels.
    ffmpeg = [imageio_ffmpeg.get_ffmpeg_exe(), "-nostdin", "-v", "error"]
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    source = subprocess.check_output([
        *ffmpeg, "-f", "lavfi", "-i", "aevalsrc=0.125*sin(2*PI*(200+100*floor(t))*t):s=16000:d=6",
        "-c:a", "aac", "-movflags", "frag_keyframe+empty_moov", "-f", "mp4", "pipe:1",
    ], creationflags=flags)
    calls = mock_service(monkeypatch, httpx.Response(200, content=source),
                         timed(sentence(100, "第一段")), timed(sentence(530, "第二段")))
    progress = []
    text = asyncio.run(transcribe(ranges=((1, 2), (4, 5)), precise=True, progress=progress))
    assert text == "[00:00:01] 第一段\n[00:00:04] 第二段"
    assert progress == [(1, 2), (2, 2)] and len(calls) == 3
    for request, hz in zip(calls[1:], (300, 600), strict=True):
        item = json.loads(request.content)["input"]["messages"][0]["content"][0]
        audio = base64.b64decode(item["input_audio"]["data"].split(",", 1)[1], validate=True)
        samples = array("h", subprocess.check_output([
            *ffmpeg, "-f", "mp3", "-i", "pipe:0", "-ar", "16000", "-ac", "1", "-f", "s16le", "pipe:1",
        ], input=audio, creationflags=flags))
        assert 15_900 <= len(samples) < 18_000
        # Count positive crossings in the middle half second, avoiding codec padding.
        crossings = sum(a <= 0 < b for a, b in zip(samples[4000:12000], samples[4001:12001]))
        assert abs(2 * crossings - hz) <= 2


def test_clipped_transcription_resumes_and_checks_offsets_before_sending(monkeypatch, audio):
    monkeypatch.setattr(speech, "_SEGMENT_SECONDS", 1)
    ranges = ((1, 3), (4, 5))
    saved = {}

    async def remember(index, value):
        saved[index] = value

    mock_service(monkeypatch, httpx.Response(200, content=audio), timed(sentence(100, "开场")),
                 timed(sentence(200, "过渡")), httpx.ReadTimeout("private-signature"))
    with pytest.raises(speech.SpeechError, match="超时"):
        asyncio.run(transcribe(precise=True, on_checkpoint=remember, ranges=ranges))
    assert list(saved) == [1, 2]
    progress = []
    calls = mock_service(monkeypatch, httpx.Response(200, content=audio), timed(sentence(100, "结尾")))
    text = asyncio.run(transcribe(precise=True, completed=saved, ranges=ranges, progress=progress))
    assert text == "[00:00:01] 开场\n[00:00:02] 过渡\n[00:00:04] 结尾"
    assert progress == [(3, 3)] and len(calls) == 2
    calls = mock_service(monkeypatch, httpx.Response(200, content=audio))
    with pytest.raises(speech.SpeechError, match="断点"):
        asyncio.run(transcribe(precise=True, completed=saved, ranges=((0, 2), (4, 5))))
    assert len(calls) == 1


def test_short_selection_beyond_two_hour_mark_on_long_source(monkeypatch, tmp_path):
    # Generate a small silent fragmented track with the real duration, avoiding
    # large test assets while exercising FFmpeg beyond the whole-video limit.
    track = tmp_path / "long.m4s"
    subprocess.run([
        imageio_ffmpeg.get_ffmpeg_exe(), "-nostdin", "-v", "error", "-f", "lavfi",
        "-i", "anullsrc=channel_layout=mono:sample_rate=8000:duration=7207",
        "-c:a", "aac", "-movflags", "frag_keyframe+empty_moov", "-f", "mp4", str(track),
    ], check=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    source = track.read_bytes()
    track.unlink()
    calls = mock_service(monkeypatch, httpx.Response(200, content=source),
                         timed(sentence(0, "起点")), timed(sentence(1000, "远端")))
    text = asyncio.run(transcribe(precise=True, ranges=((5, 6), (7201, 7206))))
    assert text == "[00:00:05] 起点\n[02:00:02] 远端"
    assert len(calls) == 3


@pytest.mark.parametrize("last", [(4, 10), (5, 6)])
def test_incomplete_source_rejected_before_first_clipped_asr_call(monkeypatch, audio, last):
    calls = mock_service(monkeypatch, httpx.Response(200, content=audio))
    with pytest.raises(speech.SpeechError, match="音轨"):
        asyncio.run(transcribe(ranges=((0, 1), last)))
    assert len(calls) == 1


@pytest.mark.parametrize("ranges", [((0, 7201),), ((-1, 2),), ((0, 2), (1, 3)), ((359999, 360000),)])
def test_invalid_clip_selection_rejected_before_download(monkeypatch, ranges):
    calls = mock_service(monkeypatch)
    with pytest.raises(speech.SpeechError):
        asyncio.run(transcribe(ranges=ranges))
    assert not calls


@pytest.mark.parametrize(("ranges", "expected"), [
    ((), "[00:00:00] 起点\n[00:00:02] 起点\n[00:00:04] 起点"),
    (((1, 2), (3, 5)), "[00:00:01] 起点\n[00:00:03] 起点"),
])
def test_personal_compatible_transcription_posts_only_mp3_and_uses_actual_offsets(monkeypatch, audio, ranges, expected):
    monkeypatch.setattr(speech, "_SEGMENT_SECONDS", 2)
    resolve = AsyncMock(side_effect=lambda url: url.copy_with(host="8.8.8.8"))
    monkeypatch.setattr(speech.model_http, "_pinned_url", resolve)
    response = {"segments": [{"start": 0.3, "end": 0.8, "text": " 起点 "}]}
    calls = mock_service(monkeypatch, httpx.Response(200, content=audio),
                         *(httpx.Response(200, json=response) for _ in range(3)))
    base = "https://voice.example.org/v1/audio/transcriptions"
    text = asyncio.run(transcribe(precise=True, base_url=base, model="test-speech", ranges=ranges))
    assert text == expected
    assert len(calls) == 1 + len(expected.splitlines()) and "authorization" not in calls[0].headers
    for request in calls[1:]:
        assert request.headers["Host"] == request.extensions["sni_hostname"] == "voice.example.org"
        assert str(request.url) == "https://8.8.8.8/v1/audio/transcriptions"
        assert request.headers["authorization"] == "Bearer " + KEY
        assert request.headers["content-type"].startswith("multipart/form-data")
        assert all(value in request.content for value in (b"test-speech", b"audio.mp3", b"verbose_json", b"segment"))
        assert b"private-signature" not in request.content and KEY.encode() not in request.content


@pytest.mark.parametrize("response", [
    httpx.Response(401, text=KEY), httpx.Response(200, json={"text": "无时间戳"}),
    httpx.Response(200, json={"segments": [{"start": 0, "end": 1, "text": KEY}]}),
    httpx.Response(200, json={"segments": [{"start": -1, "end": 1, "text": "错误"}]}),
    httpx.Response(200, json={"segments": [{"start": 0, "end": 99, "text": "错误"}]}),
])
def test_personal_asr_errors_are_private_without_provider_fallback(monkeypatch, audio, response):
    monkeypatch.setattr(speech.model_http, "_pinned_url", AsyncMock(side_effect=lambda url: url))
    calls = mock_service(monkeypatch, httpx.Response(200, content=audio), response)
    with pytest.raises(speech.SpeechError) as exc:
        asyncio.run(transcribe(precise=True, base_url="https://voice.example.org/v1", model="test-speech"))
    assert len(calls) == 2 and KEY not in str(exc.value) and "个人语音" in str(exc.value)


def test_precise_asr_uses_real_sentence_offsets_and_does_not_send_urls(monkeypatch, audio):
    monkeypatch.setattr(speech, "_SEGMENT_SECONDS", 2)
    last = {"text": "尾句", "sentence": sentence(550, "尾句")}
    calls = mock_service(
        monkeypatch, httpx.Response(200, content=audio),
        timed(sentence(1320, "第二句"), sentence(430, "第一句")),
        timed(sentence(1290, "第三句\n[00:01:24] 文本")),
        httpx.Response(200, json={"output": last}),
    )
    checkpoints = AsyncMock()
    text = asyncio.run(transcribe(precise=True, on_checkpoint=checkpoints))
    assert text == "[00:00:00] 第一句\n[00:00:01] 第二句\n[00:00:03] 第三句 [00:01:24] 文本\n[00:00:04] 尾句"
    assert len(calls) == 4 and checkpoints.await_count == 3
    for request in calls[1:]:
        assert str(request.url) == "https://dashscope.aliyuncs.com/api/v1/services/aigc/multimodal-generation/generation"
        assert request.headers["authorization"] == "Bearer " + KEY
        assert b"private-signature" not in request.content and "referer" not in request.headers
        body = json.loads(request.content)
        assert body["model"] == "qwen-audio-3.1-asr-flash"
        assert body["parameters"] == {"format": "mp3", "sample_rate": "16000", "speaker_diarization_enabled": True}
        [message] = body["input"]["messages"]
        [item] = message["content"]
        assert message["role"] == "user" and item["type"] == "input_audio"
        assert item["input_audio"]["data"].startswith("data:audio/mpeg;base64,")
    for event in checkpoints.await_args_list:
        for secret in (KEY, "private-signature", "未保留的词级数据", "speaker_id"):
            assert secret not in event.args[1]


@pytest.mark.parametrize("response", [
    timed(sentence(-1, "非法起点")), timed(sentence(6500, "超过音频")), timed(sentence(True, "类型错误")),
    timed({**sentence(200, "尚未完成"), "sentence_end": False}), timed({**sentence(200, "无终点"), "end_time": None}),
    timed({**sentence(100, "负时长"), "end_time": 50}), timed(sentence(400, KEY)),
    httpx.Response(200, json={"output": {"text": "首句。末句。", "sentence": sentence(3400, "末句。")}}),
    httpx.Response(200, json={"output": {"text": "缺失时间", "sentences": []}}),
    httpx.Response(200, json={"output": {"sentences": {}}}),
    httpx.Response(200, json={"output": {"text": ""}, "code": "AudioError"}),
    httpx.Response(400, json={"detail": KEY}), result("没有时间戳"),
])
def test_missing_precise_times_fail_without_a_billable_fallback(monkeypatch, audio, response):
    calls = mock_service(monkeypatch, httpx.Response(200, content=audio), response)
    checkpoint = AsyncMock()
    with pytest.raises(speech.SpeechError) as exc:
        asyncio.run(transcribe(precise=True, on_checkpoint=checkpoint))
    assert KEY not in str(exc.value) and len(calls) == 2
    checkpoint.assert_not_awaited()


def test_resume_reuses_verified_segments_including_silence_and_rejects_changed_audio(monkeypatch, audio):
    monkeypatch.setattr(speech, "_SEGMENT_SECONDS", 2)
    saved = {}

    async def remember(index, value):
        saved[index] = value

    mock_service(monkeypatch, httpx.Response(200, content=audio), timed(sentence(1100, "开场")),
                 httpx.Response(200, json={"output": {"text": ""}}),
                 httpx.ReadTimeout("private-signature"))
    with pytest.raises(speech.SpeechError, match="超时"):
        asyncio.run(transcribe(precise=True, on_checkpoint=remember))
    assert list(saved) == [1, 2] and saved[2].endswith("\n")
    prompt = AsyncMock()
    checkpoint = AsyncMock()
    calls = mock_service(monkeypatch, httpx.Response(200, content=audio), timed(sentence(300, "结尾")))
    result_text = asyncio.run(speech.transcribe(
        URL, api_key=KEY, precise=True, completed=saved, on_progress=prompt, on_checkpoint=checkpoint,
    ))
    assert result_text == "[00:00:01] 开场\n[00:00:04] 结尾"
    assert prompt.await_args_list == [call(3, 3)] and len(calls) == 2
    assert checkpoint.await_count == 1 and checkpoint.await_args.args[0] == 3
    for precise, completed in (
        (False, saved), (True, {2: saved[1]}), (True, {1: "bad data"}), (True, {4: saved[1]}),
    ):
        calls = mock_service(monkeypatch, httpx.Response(200, content=audio))
        with pytest.raises(speech.SpeechError, match="断点"):
            asyncio.run(transcribe(precise=precise, completed=completed))
        assert len(calls) == 1


def test_transcode_and_submit_segments(monkeypatch, audio, caplog):
    monkeypatch.setattr(speech, "_SEGMENT_SECONDS", 2)
    calls = mock_service(monkeypatch, httpx.Response(200, content=audio), result(" 开头 "), result(" "), result("结尾"))
    progress = []
    with caplog.at_level("INFO"):
        assert asyncio.run(transcribe(progress=progress)) == "[00:00:00] 开头\n[00:00:04] 结尾"
    assert progress == [(1, 3), (2, 3), (3, 3)]
    assert KEY not in caplog.text and "private-signature" not in caplog.text
    download, *requests = calls
    assert download.method == "GET" and str(download.url) == URL
    assert download.headers["referer"] == "https://www.bilibili.com/"
    assert "authorization" not in download.headers and "cookie" not in download.headers
    assert len(requests) == 3
    for request in requests:
        assert request.method == "POST" and str(request.url) == "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions"
        assert request.headers["authorization"] == "Bearer " + KEY
        assert "referer" not in request.headers and b"private-signature" not in request.content
        payload = json.loads(request.content)
        assert payload["model"] == "qwen3-asr-flash" and payload["stream"] is False
        [message] = payload["messages"]
        [item] = message["content"]
        assert message["role"] == "user" and item["type"] == "input_audio"
        prefix, data = item["input_audio"]["data"].split(",", 1)
        assert prefix == "data:audio/mpeg;base64" and len(data) < 10_000_000
        assert base64.b64decode(data, validate=True).startswith(b"ID3")


@pytest.mark.parametrize("url", [
    "https://127.0.0.1/audio", "http://a.bilivideo.com/audio", "https://a.bilivideo.com.other.test/",
    "https://user:pass@a.bilivideo.com/", "https://a.bilivideo.com:444/audio",
])
def test_unsafe_audio_url_is_never_fetched(monkeypatch, url):
    calls = mock_service(monkeypatch)
    with pytest.raises(speech.SpeechError, match="地址"):
        asyncio.run(transcribe(url))
    assert not calls


@pytest.mark.parametrize(("response", "message"), [
    (httpx.Response(302, headers={"location": "https://example.org/"}), "下载"),
    (httpx.Response(206, content=b"partial"), "下载"),
    (httpx.Response(200, content=b""), "音轨"),
    (httpx.Response(200, content=b"not MP4"), "音轨"),
    (httpx.Response(200, headers={"content-length": "999999999"}), "超过"),
])
def test_invalid_download_stops_before_asr(monkeypatch, response, message):
    calls = mock_service(monkeypatch, response)
    with pytest.raises(speech.SpeechError, match=message) as exc:
        asyncio.run(transcribe())
    assert len(calls) == 1 and "private-signature" not in str(exc.value)


def test_external_audio_download_retry_reports_progress_and_charges_once(monkeypatch, audio):
    url = "https://cdn.googlevideo.com/audio.mp4?signature=private"
    attempts = []

    async def download(link, destination, on_progress):
        attempts.append(link)
        assert not destination.exists()
        if len(attempts) == 1:
            destination.write_bytes(b"partial")
            raise httpx.ReadError("private")
        destination.write_bytes(audio)
        await on_progress(len(audio), len(audio))

    monkeypatch.setattr(speech.platforms, "download", download)
    calls = mock_service(monkeypatch, result("课堂笔记"))
    progress = AsyncMock()
    assert asyncio.run(transcribe(url, external=True, on_stage=progress)) == "[00:00:00] 课堂笔记"
    assert attempts == [url, url] and len(calls) == 1
    assert progress.await_args_list == [
        call("retry", 0, None), call("download", len(audio), len(audio)), call("split", 0, None),
    ]


def test_download_timeout_retries_only_once_without_charging(monkeypatch):
    calls = mock_service(monkeypatch, httpx.ReadTimeout("private-signature"), httpx.ReadTimeout("private-signature"))
    progress = AsyncMock()
    with pytest.raises(speech.SpeechError, match="超时") as exc:
        asyncio.run(transcribe(on_stage=progress))
    assert len(calls) == 2 and "private-signature" not in str(exc.value)
    progress.assert_awaited_once_with("retry", 0, None)


def test_stream_limit_without_content_length(monkeypatch):
    class AudioStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"a" * 131072
            yield b"b" * 131072
            pytest.fail("Reading continued after exceeding the download limit")

    monkeypatch.setattr(speech, "_MAX_DOWNLOAD", 150000)
    response = httpx.Response(200, stream=AudioStream())
    mock_service(monkeypatch, response)
    with pytest.raises(speech.SpeechError, match="超过"):
        asyncio.run(transcribe())
    assert response.is_closed


def test_reject_long_audio_before_charging(monkeypatch, audio):
    monkeypatch.setattr(speech, "_SEGMENT_SECONDS", 2)
    monkeypatch.setattr(speech, "_MAX_SECONDS", 4)
    calls = mock_service(monkeypatch, httpx.Response(200, content=audio))
    with pytest.raises(speech.SpeechError, match="2 小时"):
        asyncio.run(transcribe())
    assert len(calls) == 1


@pytest.mark.parametrize(("response", "message"), [
    (httpx.Response(403, content=KEY), "鉴权"),
    (httpx.Response(429, content=KEY), "受限"),
    (httpx.Response(503, content=KEY), "失败"),
    (httpx.ReadTimeout(KEY), "超时"),
    (httpx.Response(200, content=KEY), "完整"),
    (httpx.Response(200, content=b"a" * 524289), "完整"),
    (result(KEY, "length"), "完整"),
    (result("  "), "有效语音"),
])
def test_asr_errors_do_not_leak_or_retry(monkeypatch, audio, response, message):
    calls = mock_service(monkeypatch, httpx.Response(200, content=audio), response)
    with pytest.raises(speech.SpeechError, match=message) as exc:
        asyncio.run(transcribe())
    assert len(calls) == 2 and KEY not in str(exc.value)


@pytest.mark.parametrize("suffix", ["末", "末尾"])
def test_long_transcript_limit_counts_all_segments_and_timestamps(monkeypatch, audio, suffix):
    monkeypatch.setattr(speech, "_SEGMENT_SECONDS", 2)
    first = "字" * 120_000
    second = "文" * (120_000 - len("[00:00:00] \n[00:00:02] \n[00:00:04] 末"))
    calls = mock_service(monkeypatch, httpx.Response(200, content=audio), result(first), result(second), result(suffix))
    if suffix == "末":
        assert asyncio.run(transcribe()) == f"[00:00:00] {first}\n[00:00:02] {second}\n[00:00:04] 末"
    else:
        with pytest.raises(speech.SpeechError, match="240,000"):
            asyncio.run(transcribe())
    assert len(calls) == 4


def test_cancel_terminates_ffmpeg(monkeypatch, audio):
    calls = mock_service(monkeypatch, httpx.Response(200, content=audio))
    started = asyncio.Event()
    process = MagicMock()
    process.__enter__.return_value = process
    process.poll.side_effect = started.set
    monkeypatch.setattr(subprocess, "Popen", MagicMock(return_value=process))

    async def cancel():
        task = asyncio.create_task(transcribe())
        await asyncio.wait_for(started.wait(), timeout=2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(cancel())
    process.kill.assert_called_once()
    process.__exit__.assert_called_once()
    assert len(calls) == 1


def test_cancel_asr_closes_response_and_skips_remaining_segments(monkeypatch, audio):
    started = asyncio.Event()

    class Pending(httpx.AsyncByteStream):
        async def __aiter__(self):
            started.set()
            await asyncio.Future()
            yield b""

    monkeypatch.setattr(speech, "_SEGMENT_SECONDS", 2)
    response = httpx.Response(200, stream=Pending())
    calls = mock_service(monkeypatch, httpx.Response(200, content=audio), response)

    async def cancel():
        task = asyncio.create_task(transcribe())
        await asyncio.wait_for(started.wait(), timeout=5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(cancel())
    assert response.is_closed and len(calls) == 2
