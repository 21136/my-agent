from __future__ import annotations

import ipaddress
import sys
from pathlib import Path

import pytest

_AGENT_CORE = Path(__file__).resolve().parents[1]
if str(_AGENT_CORE) not in sys.path:
    sys.path.insert(0, str(_AGENT_CORE))

from tools.builtin import understand_video as video


def test_accepts_only_public_bilibili_or_douyin_video_urls(monkeypatch):
    monkeypatch.setattr(video, "_resolve_public_host", lambda _host, _port: ["8.8.8.8"])
    assert video._validate_url("https://www.bilibili.com/video/BV1xx411c7mD")
    assert video._validate_url("https://www.douyin.com/video/7123456789012345678")
    for url in (
        "http://www.bilibili.com/video/BV1xx411c7mD",
        "https://bilibili.com.evil.example/video/BV1xx411c7mD",
        "https://127.0.0.1/video/BV1xx411c7mD",
        "https://www.douyin.com@127.0.0.1/video/1",
        "https://example.com/video/1",
    ):
        with pytest.raises(video.VideoUnderstandingError):
            video._validate_url(url)


def test_dns_resolution_rejects_any_non_public_answer(monkeypatch):
    monkeypatch.setattr(video, "_query_doh_public", lambda _host: ["8.8.8.8"])
    with pytest.raises(video.VideoUnderstandingError, match="public"):
        video._resolve_worker_addresses("www.bilibili.com", lambda *_a, **_k: ["8.8.8.8", "10.0.0.8"])


def test_socket_policy_rejects_private_and_non_https_targets():
    with pytest.raises(video.VideoUnderstandingError, match="public"):
        video._assert_public_address("192.168.1.3")
    with pytest.raises(video.VideoUnderstandingError, match="mapped IPv6"):
        video._assert_public_address("::ffff:127.0.0.1")
    with pytest.raises(video.VideoUnderstandingError, match="mapped IPv6"):
        video._assert_public_address("::ffff:8.8.8.8")
    video._assert_public_address("8.8.8.8")


def test_local_model_path_is_explicit_and_never_downloaded(tmp_path, monkeypatch):
    monkeypatch.setenv("MY_AGENT_VIDEO_PYTHON", str(tmp_path / "python.exe"))
    resolved = video._resolve_runtime(tmp_path)
    assert resolved == (tmp_path / "python.exe").resolve()
    assert video.DEFAULT_MODEL_NAME == "base"
    assert video.DEFAULT_MODEL_DIR == Path("data/video-understanding-runtime/models/faster-whisper-base")
    import inspect
    assert "local_files_only=True" in inspect.getsource(video._transcribe)


def test_worker_command_uses_fixed_module_entry_and_no_shell(tmp_path):
    command, kwargs = video._worker_command(
        tmp_path / "python.exe", Path("F:/sandbox/agent-core/tools/builtin/understand_video.py"), "metadata", "https://www.bilibili.com/video/BV1xx411c7mD", tmp_path,
    )
    assert command[:6] == [str(tmp_path / "python.exe"), "-I", "-X", "utf8", str(Path("F:/sandbox/agent-core/tools/builtin/understand_video.py")), "--worker"]
    assert "--mode" in command and "metadata" in command
    assert kwargs["shell"] is False
    assert kwargs["timeout"] <= video.MAX_WALL_SECONDS
    assert "cookies" not in " ".join(command).lower()


def test_transcript_payload_marks_content_source_and_limits_fields():
    transcript = video._normalize_transcript(
        [{"start": 2.25, "text": "字幕"}], source="subtitles", title="标题", duration=3.0,
    )
    assert transcript["text"] == "字幕"
    assert transcript["source"] == "subtitles"
    assert transcript["segments"] == [{"start": 2.25, "text": "字幕"}]
    with pytest.raises(video.VideoUnderstandingError):
        video._normalize_transcript([{"start": -1, "text": "bad"}], source="asr", title="", duration=3.0)


def test_result_never_treats_description_as_transcript():
    payload = video._public_result({"title": "标题", "description": "简介不可作视频内容", "duration": 12})
    assert payload["title"] == "标题"
    assert payload["transcript"]["text"] == ""
    assert payload["transcript"]["source"] == "unavailable"
    assert payload["limitations"]
    assert "简介不可作视频内容" not in payload["transcript"]["text"]


def test_frame_persistence_requires_paths_and_stays_under_agent_data(tmp_path):
    class Paths:
        agent_root = tmp_path
        data = tmp_path / "data"

        def to_agent_relative(self, path):
            return Path(path).resolve().relative_to(tmp_path.resolve()).as_posix()

    Paths.data.mkdir()
    frame = video._frame_record(Paths(), b"jpeg-data", at_seconds=3.5, request_id="request-123")
    assert frame["time_seconds"] == 3.5
    saved = tmp_path / frame["path"]
    assert saved.is_file()
    assert saved.read_bytes() == b"jpeg-data"
    assert frame["bytes"] == 9
    assert frame["sha256"] == __import__("hashlib").sha256(b"jpeg-data").hexdigest()
    assert frame["request_id"] == "request-123"
    assert saved.resolve().is_relative_to((tmp_path / "data" / "video-understanding").resolve())


def test_worker_egress_policy_checks_allowlisted_host_and_actual_connect_ip(monkeypatch):
    import socket
    monkeypatch.setattr(socket, "getaddrinfo", socket.getaddrinfo)
    monkeypatch.setattr(socket.socket, "connect", socket.socket.connect)
    monkeypatch.setattr(socket.socket, "connect_ex", socket.socket.connect_ex)
    monkeypatch.setattr(socket.socket, "sendto", socket.socket.sendto)
    if hasattr(socket.socket, "sendmsg"):
        monkeypatch.setattr(socket.socket, "sendmsg", socket.socket.sendmsg)
    video._NETWORK_ALLOWED_IPS.clear()
    video._install_worker_network_policy()
    with pytest.raises(OSError, match="non-HTTPS or non-platform"):
        __import__("socket").getaddrinfo("attacker.example", 443, type=__import__("socket").SOCK_STREAM)
    with pytest.raises(OSError, match="only port 443"):
        video._guard_socket_destination(type("Sock", (), {"family": 2, "type": 1})(), ("8.8.8.8", 80))
    video._NETWORK_ALLOWED_IPS.add("8.8.8.8")
    video._guard_socket_destination(type("Sock", (), {"family": 2, "type": 1})(), ("8.8.8.8", 443))
    with pytest.raises(OSError, match="unverified DNS"):
        video._guard_socket_destination(type("Sock", (), {"family": 2, "type": 1})(), ("1.1.1.1", 443))


def test_worker_env_and_yt_dlp_source_do_not_enable_proxy_or_cookies(tmp_path):
    command, kwargs = video._worker_command(
        tmp_path / "py.exe", Path("F:/sandbox/agent-core/tools/builtin/understand_video.py"), "understand",
        "https://www.bilibili.com/video/BV1xx411c7mD", tmp_path,
    )
    assert "-I" in command
    assert not any("proxy" in name.lower() for name in kwargs["env"] if name not in {"NO_PROXY"})
    metadata = video._metadata_download_options(tmp_path)
    media = video._safe_media_download_options(tmp_path, ffmpeg=None, media_kind="audio")
    for options in (metadata, media):
        assert options["cookiefile"] is None
        assert options["cookiesfrombrowser"] is None
        assert options["plugin_dirs"] == []
        assert options["proxy"] == ""


def test_ffmpeg_never_accepts_remote_url_and_uses_protocol_allowlist():
    import inspect
    assert "-protocol_whitelist" in inspect.getsource(video._ffmpeg_audio)
    assert "-protocol_whitelist" in inspect.getsource(video._extract_frames)
    assert "pipe:1" in inspect.getsource(video._extract_frames)


def test_default_path_resolves_ffmpeg_even_when_frames_are_not_requested(tmp_path, monkeypatch):
    monkeypatch.setenv("MY_AGENT_FFMPEG", str(tmp_path / "ffmpeg.exe"))
    expected = tmp_path / "ffmpeg.exe"
    expected.write_bytes(b"ffmpeg-placeholder")
    assert video._resolve_ffmpeg(tmp_path) == expected.resolve()


def test_ytdlp_media_download_is_single_native_format_without_external_merger(tmp_path):
    options = video._safe_media_download_options(tmp_path, ffmpeg=Path("C:/runtime/bin/ffmpeg.exe"), media_kind="video")
    assert "+" not in options["format"]
    assert options["external_downloader"] is None
    assert options["postprocessors"] == []
    assert options["hls_prefer_native"] is True
    assert options["fixup"] == "never"
    assert "ffmpeg_location" not in options


def test_ffmpeg_receives_only_bounded_pipe_input_and_pipe_protocol(monkeypatch):
    calls = []
    class Completed:
        returncode = 0
        stdout = b"wav"
    def run(command, **kwargs):
        calls.append((command, kwargs))
        return Completed()
    monkeypatch.setattr(video.subprocess, "run", run)
    valid_mp4 = b"\x00\x00\x00\x18ftypisom" + b"container"
    assert video._ffmpeg_audio(Path("C:/runtime/bin/ffmpeg.exe"), valid_mp4, 2.0) == b"wav"
    command, kwargs = calls[0]
    assert command[command.index("-protocol_whitelist") + 1] == "pipe"
    assert command[-1] == "pipe:1" and "pipe:0" in command
    assert kwargs["input"] == valid_mp4
    assert str(Path("C:/runtime/bin/ffmpeg.exe")) in command
    assert "-i" in command and command[command.index("-i") + 1] == "pipe:0"
    assert command[command.index("-f") + 1] == "mp4"


def test_ffmpeg_rejects_local_playlist_content_before_launch(monkeypatch):
    launched = []
    monkeypatch.setattr(video.subprocess, "run", lambda *args, **kwargs: launched.append((args, kwargs)))
    with pytest.raises(video.VideoUnderstandingError, match="supported MP4/WebM"):
        video._ffmpeg_audio(Path("C:/runtime/bin/ffmpeg.exe"), b"file 'C:/private/secret.txt'\n", 2.0)
    assert not launched


def test_asr_uses_closed_temp_file_and_local_only_model(monkeypatch, tmp_path):
    calls = {}
    class FakeModel:
        def __init__(self, model_dir, **kwargs):
            calls["model_dir"] = model_dir
            calls["kwargs"] = kwargs
        def transcribe(self, audio_path, **kwargs):
            calls["audio_path"] = audio_path
            assert Path(audio_path).read_bytes() == b"wave"
            return iter([type("Segment", (), {"start": 0.5, "text": "recognized"})()]), object()
    monkeypatch.setattr(video, "SANDBOX_ROOT", tmp_path)
    model_dir = tmp_path / video.DEFAULT_MODEL_DIR
    model_dir.mkdir(parents=True)
    import types
    fake_module = types.SimpleNamespace(WhisperModel=FakeModel)
    monkeypatch.setitem(sys.modules, "faster_whisper", fake_module)
    result = video._transcribe(b"wave", 2.0, tmp_path)
    assert result == [{"start": 0.5, "text": "recognized"}]
    assert calls["kwargs"]["local_files_only"] is True
    assert Path(calls["audio_path"]).is_file() is False, "ASR temp input must be removed after local recognition"


def test_cancel_event_is_checked_before_any_network_or_worker_start(monkeypatch):
    class Cancel:
        def is_set(self):
            return True
    def must_not_validate(_url):
        raise AssertionError("cancelled work must not validate or access network")
    monkeypatch.setattr(video, "_validate_url", must_not_validate)
    result = video.run({"url": "https://www.bilibili.com/video/BV1xx411c7mD"}, cancel_event=Cancel())
    assert result.data["status"] == "cancelled"
    assert result.data["transcript"]["text"] == ""


def test_cancelled_managed_worker_terminates_process_tree_before_return(monkeypatch, tmp_path):
    class Cancel:
        def __init__(self): self.calls = 0
        def is_set(self):
            self.calls += 1
            return self.calls > 1
    monkeypatch.setattr(video, "_terminate_process_tree", lambda process, job: calls.append((process, job)))
    monkeypatch.setattr(video, "_close_windows_job", lambda _job: None)
    calls = []
    class Process:
        pid = 123
        returncode = None
        def poll(self): return None
        def communicate(self, timeout=None):
            if timeout is None:
                self.returncode = -9
                return b"", b""
            raise __import__("subprocess").TimeoutExpired("worker", timeout)
        def wait(self, timeout=None): self.returncode = -9
        def kill(self): self.returncode = -9
    monkeypatch.setattr(video, "_spawn_managed_worker", lambda *_args, **_kwargs: (Process(), object()))
    with pytest.raises(video.WorkerCancelled):
        video._run_worker_process(["python"], {"timeout": 10}, cancel_event=Cancel(), temp_dir=tmp_path)
    assert calls



def test_fake_ip_dns_uses_pinned_doh_only_for_fake_ip_and_rejects_bad_answers(monkeypatch):
    fake = ["198.18.1.107"]
    monkeypatch.setattr(video, "_query_doh_public", lambda host: ["58.63.237.26"])
    addresses = video._resolve_worker_addresses("www.bilibili.com", lambda *_a, **_k: fake)
    assert addresses == ["58.63.237.26"]
    monkeypatch.setattr(video, "_query_doh_public", lambda host: ["10.0.0.2"])
    with pytest.raises(video.VideoUnderstandingError, match="public"):
        video._resolve_worker_addresses("www.bilibili.com", lambda *_a, **_k: fake)


def test_system_dns_private_answers_do_not_fall_back_to_doh(monkeypatch):
    calls = []
    monkeypatch.setattr(video, "_query_doh_public", lambda host: calls.append(host) or ["58.63.237.26"])
    with pytest.raises(video.VideoUnderstandingError, match="public"):
        video._resolve_worker_addresses("www.bilibili.com", lambda *_a, **_k: ["10.0.0.9"])
    assert calls == []


def test_https_connection_survives_guard_while_plain_http_is_denied(monkeypatch):
    import http.client
    import types
    monkeypatch.setattr(http.client.HTTPConnection, "connect", video._ORIGINAL_HTTP_CONNECT)
    monkeypatch.setattr(video, "_ORIGINAL_HTTP_CONNECT", lambda connection: setattr(connection, "sock", object()))
    monkeypatch.setattr(sys, "meta_path", list(sys.meta_path))
    video._install_worker_network_policy()
    connection = http.client.HTTPSConnection("www.bilibili.com", 443)
    connection._context = types.SimpleNamespace(wrap_socket=lambda sock, server_hostname: (sock, server_hostname))
    connection.connect()
    assert connection.sock == (connection.sock[0], "www.bilibili.com")
    with pytest.raises(OSError, match="requires HTTPS"):
        http.client.HTTPConnection("www.bilibili.com", 443).connect()


def test_worker_popen_kwargs_are_compatible_with_real_process_launch(tmp_path):
    command, kwargs = video._worker_command(sys.executable, Path(__file__), "understand",
        "https://www.bilibili.com/video/BV1xx411c7mD", tmp_path)
    assert "capture_output" not in kwargs and "check" not in kwargs
    assert kwargs["stdout"] == video.subprocess.PIPE
    assert kwargs["stderr"] == video.subprocess.PIPE


@pytest.mark.skipif(__import__("os").name != "nt", reason="Windows Job Object process-tree integration")
def test_windows_job_cancellation_kills_worker_and_grandchild(tmp_path):
    import os
    import threading
    import time
    pid_file = tmp_path / "pids.txt"
    script = tmp_path / "spawn-grandchild.py"
    script.write_text(
        "import os, pathlib, subprocess, sys, time\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(90)'])\n"
        f"pathlib.Path({str(pid_file)!r}).write_text(str(os.getpid()) + ' ' + str(child.pid))\n"
        "time.sleep(90)\n", encoding="utf-8")
    cancel = threading.Event()
    def cancel_after_launch():
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and not pid_file.exists():
            time.sleep(0.05)
        cancel.set()
    threading.Thread(target=cancel_after_launch, daemon=True).start()
    command = [sys.executable, "-I", str(script)]
    kwargs = {"stdout": video.subprocess.PIPE, "stderr": video.subprocess.PIPE,
              "stdin": video.subprocess.DEVNULL, "timeout": 20,
              "creationflags": getattr(video.subprocess, "CREATE_NO_WINDOW", 0)}
    with pytest.raises(video.WorkerCancelled):
        video._run_worker_process(command, kwargs, cancel_event=cancel, temp_dir=tmp_path)
    assert pid_file.exists()
    for pid in map(int, pid_file.read_text().split()):
        with pytest.raises(OSError):
            os.kill(pid, 0)



def test_doh_uses_fixed_public_bootstrap_tls_sni_and_validates_dns_answer(monkeypatch):
    import http.client
    import ssl
    calls = {"connect": [], "sni": [], "sent": []}
    class RawSocket:
        def settimeout(self, _timeout): pass
        def connect(self, address): calls["connect"].append(address)
        def close(self): pass
    class TlsSocket:
        def sendall(self, data): calls["sent"].append(data.decode("ascii"))
        def close(self): pass
    class Context:
        def wrap_socket(self, raw, *, server_hostname):
            calls["sni"].append(server_hostname)
            return TlsSocket()
    class Response:
        status = 200
        def __init__(self, _tls): pass
        def begin(self): pass
        def getheader(self, name): return None if name == "Content-Length" else None
        def read(self, _length):
            query = calls["sent"][-1]
            if "type=AAAA" not in query:
                payload = {"Status": 0, "Question": {"name": "www.bilibili.com.", "type": 1},
                           "Answer": [{"name": "www.bilibili.com.", "type": 1, "data": "58.63.237.26"}]}
            else:
                payload = {"Status": 0, "Question": {"name": "www.bilibili.com.", "type": 28}, "Answer": []}
            return __import__("json").dumps(payload).encode()
    monkeypatch.setattr(video.socket, "socket", lambda *_args, **_kwargs: RawSocket())
    monkeypatch.setattr(ssl, "create_default_context", lambda: Context())
    monkeypatch.setattr(http.client, "HTTPResponse", Response)
    addresses = video._query_doh_public("www.bilibili.com")
    assert addresses == ["58.63.237.26"]
    assert calls["connect"] == [("223.5.5.5", 443), ("223.5.5.5", 443)]
    assert calls["sni"] == ["dns.alidns.com", "dns.alidns.com"]
    assert all("Host: dns.alidns.com" in request for request in calls["sent"])


def test_run_passes_default_ffmpeg_into_worker_without_frames(tmp_path, monkeypatch):
    runtime = tmp_path / "python.exe"
    runtime.write_bytes(b"placeholder")
    ffmpeg = tmp_path / "ffmpeg.exe"
    ffmpeg.write_bytes(b"placeholder")
    monkeypatch.setattr(video, "_validate_url", lambda _url: "https://www.bilibili.com/video/BV1xx411c7mD")
    monkeypatch.setattr(video, "_resolve_runtime", lambda _root: runtime)
    monkeypatch.setattr(video, "_resolve_ffmpeg", lambda _root: ffmpeg)
    captured = {}
    def run_worker(command, kwargs, **_options):
        captured["command"] = command
        payload = {"status": "partial", "title": "T", "duration": 2,
                   "transcript": {"source": "unavailable", "segments": []}, "frames": [], "limitations": []}
        return video.subprocess.CompletedProcess(command, 0, __import__("json").dumps(payload).encode(), b"")
    monkeypatch.setattr(video, "_run_worker_process", run_worker)
    class Paths:
        data = tmp_path / "data"
        def to_agent_relative(self, path): return Path(path).resolve().relative_to(tmp_path.resolve()).as_posix()
    Paths.data.mkdir()
    result = video.run({"url": "https://www.bilibili.com/video/BV1xx411c7mD"}, paths=Paths())
    assert result.data["status"] == "partial"
    assert "--ffmpeg" in captured["command"]
    assert str(ffmpeg) in captured["command"]




def test_empty_system_dns_uses_only_fixed_pinned_doh_fallback(monkeypatch):
    monkeypatch.setattr(video, "_query_doh_public", lambda host: ["58.63.237.26"])
    assert video._resolve_worker_addresses("www.bilibili.com", lambda *_a, **_k: []) == ["58.63.237.26"]


def test_worker_json_is_one_utf8_line_without_progress_or_console_encoding(tmp_path):
    import io
    import types
    raw = io.BytesIO()
    stream = types.SimpleNamespace(buffer=raw, flush=lambda: None)
    video._emit_worker_json({"title": "测试标题", "status": "complete"}, stream=stream)
    assert raw.getvalue() == b'{"title":"\xe6\xb5\x8b\xe8\xaf\x95\xe6\xa0\x87\xe9\xa2\x98","status":"complete"}\n'


def test_worker_python_forces_utf8_mode_before_script(tmp_path):
    command, _kwargs = video._worker_command(
        tmp_path / "python.exe", Path("F:/sandbox/agent-core/tools/builtin/understand_video.py"),
        "understand", "https://www.bilibili.com/video/BV1xx411c7mD", tmp_path,
    )
    assert command[:5] == [str(tmp_path / "python.exe"), "-I", "-X", "utf8",
                           str(Path("F:/sandbox/agent-core/tools/builtin/understand_video.py"))]


def test_all_ytdlp_modes_disable_progress_output(tmp_path):
    metadata = video._metadata_download_options(tmp_path)
    media = video._safe_media_download_options(tmp_path, ffmpeg=None, media_kind="audio")
    assert metadata["noprogress"] is True
    assert media["noprogress"] is True



def test_ytdlp_audio_and_video_downloads_use_separate_single_native_formats(tmp_path):
    audio = video._safe_media_download_options(tmp_path, ffmpeg=Path("C:/runtime/bin/ffmpeg.exe"), media_kind="audio")
    picture = video._safe_media_download_options(tmp_path, ffmpeg=Path("C:/runtime/bin/ffmpeg.exe"), media_kind="video")
    assert audio["format"].startswith("bestaudio")
    assert picture["format"].startswith("bestvideo")
    assert "+" not in audio["format"] and "+" not in picture["format"]
    assert audio["outtmpl"] != picture["outtmpl"]
    for options in (audio, picture):
        assert options["external_downloader"] is None
        assert options["postprocessors"] == []
        assert options["hls_prefer_native"] is True
        assert "ffmpeg_location" not in options


def test_video_failure_does_not_discard_successful_local_asr(tmp_path, monkeypatch):
    import types
    class FakeYoutubeDL:
        def __init__(self, _options): pass
        def __enter__(self): return self
        def __exit__(self, *_args): return False
        def extract_info(self, _url, download=True):
            assert download is True
            return {"title": "Test title", "duration": 10.0, "description": "not transcript"}
    fake_ytdlp = types.SimpleNamespace(
        YoutubeDL=FakeYoutubeDL,
        utils=types.SimpleNamespace(match_filter_func=lambda _filter: None),
    )
    monkeypatch.setitem(sys.modules, "yt_dlp", fake_ytdlp)
    calls = []
    audio = tmp_path / "audio.m4a"
    audio.write_bytes(b"audio")
    def download(_ytdlp, _url, _temp_dir, _ffmpeg, *, media_kind):
        calls.append(media_kind)
        if media_kind == "video":
            raise video.VideoUnderstandingError("no safe single video format was available", "download_failed")
        return audio
    monkeypatch.setattr(video, "_download_media", download)
    monkeypatch.setattr(video, "_ffmpeg_audio", lambda *_args: b"bounded wave")
    monkeypatch.setattr(video, "_transcribe", lambda *_args: [{"start": 1.25, "text": "recognized speech"}])
    monkeypatch.setattr(video, "_extract_frames", lambda *_args: pytest.fail("failed video download must not start ffmpeg"))
    payload = video._worker_understand(
        "https://www.bilibili.com/video/BV1xx411c7mD", tmp_path, include_frames=True,
        ffmpeg=Path("C:/runtime/bin/ffmpeg.exe"),
    )
    assert calls == ["audio", "video"]
    assert payload["transcript"] == {"source": "asr", "segments": [{"start": 1.25, "text": "recognized speech"}]}
    assert payload["status"] == "partial"
    assert payload["frame_bytes"] == []
    assert any("video" in item.lower() and "failed" in item.lower() for item in payload["limitations"])



def test_short_video_frame_sampling_is_uniform_and_at_least_three(tmp_path, monkeypatch):
    import base64
    calls = []
    monkeypatch.setattr(video, "_media_bytes_and_demuxer", lambda _media: (b"valid", "mp4"))
    def fake_run(command, **_kwargs):
        calls.append(float(command[command.index("-ss") + 1]))
        return video.subprocess.CompletedProcess(command, 0, b"jpeg-frame", b"")
    monkeypatch.setattr(video.subprocess, "run", fake_run)
    frames = video._extract_frames(Path("C:/runtime/bin/ffmpeg.exe"), Path("local.mp4"), 69.0)
    assert calls == [17.25, 34.5, 51.75]
    assert len(frames) == 3
    assert [item["time_seconds"] for item in frames] == calls
    assert base64.b64decode(frames[0]["jpeg_b64"]) == b"jpeg-frame"


def test_frame_sampling_stops_at_total_payload_byte_limit(tmp_path, monkeypatch):
    import base64
    monkeypatch.setattr(video, "_media_bytes_and_demuxer", lambda _media: (b"valid", "mp4"))
    monkeypatch.setattr(video.subprocess, "run", lambda command, **_kwargs:
        video.subprocess.CompletedProcess(command, 0, b"x" * 400_000, b""))
    frames = video._extract_frames(Path("C:/runtime/bin/ffmpeg.exe"), Path("local.mp4"), 69.0)
    assert len(frames) == 2
    assert sum(len(base64.b64decode(item["jpeg_b64"])) for item in frames) <= video.MAX_FRAME_PAYLOAD_BYTES


def test_frame_results_disclose_uniform_sampling_is_not_full_video_review():
    payload = video._public_result({"status": "complete", "duration": 69, "title": "T",
                                    "transcript": {"source": "subtitles", "segments": []},
                                    "frames": [], "limitations": ["Frames are uniformly sampled snapshots, not a complete viewing of the video."]})
    assert any("not a complete viewing" in limitation for limitation in payload["limitations"])



def test_douyin_fresh_cookie_gate_becomes_structured_chinese_unavailable_result(tmp_path):
    class Paths:
        data = tmp_path / "data"
        def to_agent_relative(self, path): return Path(path).resolve().relative_to(tmp_path.resolve()).as_posix()
    Paths.data.mkdir()
    payload = {
        "status": "failed", "title": "", "duration": 0,
        "description": "网页简介不能作为视频内容",
        "transcript": {"source": "unavailable", "segments": []}, "frames": [],
        "limitations": ["worker failed safely (DownloadError: [Douyin] Fresh cookies (not necessarily logged in) are needed <- ExtractorError)"]
    }
    result = video._materialize_result(
        Paths(), "https://www.douyin.com/video/7586265149888105765", payload,
        include_frames=False, duration_ms=1,
    )
    data = result.data
    assert data["status"] == "unavailable"
    assert data["access_state"] == "fresh_session_cookie_required_by_platform"
    assert data["title"] == ""
    assert data["transcript"]["source"] == "unavailable"
    assert data["transcript"]["text"] == ""
    assert data["frames"] == []
    assert len(data["limitations"]) == 1
    notice = data["limitations"][0]
    assert "新的会话 cookie" in notice
    assert "不会读取浏览器登录信息或绕过验证" in notice
    assert "未取得视频" in notice
    assert "不表示" in notice and "登录或付费" in notice
    assert "Fresh cookies" not in notice
    assert "网页简介不能作为视频内容" not in notice


def test_cookie_gate_classification_does_not_apply_to_other_douyin_failures_or_bilibili(tmp_path):
    class Paths:
        data = tmp_path / "data"
        def to_agent_relative(self, path): return Path(path).resolve().relative_to(tmp_path.resolve()).as_posix()
    Paths.data.mkdir()
    raw = {"status": "failed", "title": "", "duration": 0,
           "transcript": {"source": "unavailable", "segments": []}, "frames": [],
           "limitations": ["network timeout"]}
    douyin = video._materialize_result(Paths(), "https://www.douyin.com/video/7586265149888105765", dict(raw),
                                       include_frames=False, duration_ms=1).data
    bili = video._materialize_result(Paths(), "https://www.bilibili.com/video/BV1xx411c7mD",
                                     {**raw, "limitations": ["Fresh cookies are needed"]},
                                     include_frames=False, duration_ms=1).data
    assert "access_state" not in douyin
    assert douyin["status"] == "failed"
    assert "access_state" not in bili
    assert bili["status"] == "failed"
    assert bili["transcript"]["text"] == ""
