from pathlib import Path

from tools.builtin import understand_video as video


class Paths:
    def __init__(self, root: Path):
        self.data = root / "data"
        self.data.mkdir(exist_ok=True)

    def to_agent_relative(self, path):
        return Path(path).resolve().relative_to(self.data.resolve()).as_posix()


def test_local_partial_failures_report_fixed_stage_diagnostics_without_exception_text(tmp_path, monkeypatch):
    import types

    class FakeYoutubeDL:
        def __init__(self, _options): pass
        def __enter__(self): return self
        def __exit__(self, *_args): return False
        def extract_info(self, _url, download=True):
            return {"title": "safe title", "duration": 10.0}

    fake_ytdlp = types.SimpleNamespace(
        YoutubeDL=FakeYoutubeDL,
        utils=types.SimpleNamespace(match_filter_func=lambda _filter: None),
    )
    monkeypatch.setitem(__import__("sys").modules, "yt_dlp", fake_ytdlp)
    monkeypatch.setattr(video, "_download_media", lambda *_args, **_kwargs: Path("does-not-matter"))
    secret_error = RuntimeError(
        "https://user:pass@media.example/video?token=TOPSECRET cookie=COOKIESECRET "
        "path=C:/Users/alice/private.mp4 ip=203.0.113.7 stderr=PRIVATE_STDERR"
    )
    monkeypatch.setattr(video, "_ffmpeg_audio", lambda *_args: (_ for _ in ()).throw(secret_error))
    monkeypatch.setattr(video, "_extract_frames", lambda *_args: (_ for _ in ()).throw(secret_error))

    payload = video._worker_understand(
        "https://www.douyin.com/video/1234567890", tmp_path, include_frames=True,
        ffmpeg=Path("ffmpeg.exe"),
    )

    assert payload["status"] == "partial"
    diagnostics = payload["diagnostics"]
    assert [(item["stage"], item["code"]) for item in diagnostics] == [
        ("transcription", "unknown"), ("frame_extraction", "unknown")
    ]
    rendered = repr({"diagnostics": diagnostics, "limitations": payload["limitations"]})
    for secret in ("TOPSECRET", "COOKIESECRET", "PRIVATE_STDERR", "C:/Users/alice", "203.0.113.7", "media.example"):
        assert secret not in rendered
    assert all(set(item) == {"stage", "code", "message", "suggestion"} for item in diagnostics)


def test_materialize_result_accepts_only_known_worker_diagnostic_fields(tmp_path):
    paths = Paths(tmp_path)
    payload = {
        "status": "partial", "title": "safe", "duration": 3,
        "transcript": {"source": "unavailable", "segments": []}, "frames": [],
        "limitations": [],
        "diagnostics": [
            video._diagnostic("transcription", "dependency_missing"),
            {"stage": "evil-stage", "code": "unknown", "message": "INJECTED_SECRET",
             "suggestion": "https://attacker.example/?token=INJECTED", "extra": "INJECTED_SECRET"},
            "INJECTED_SECRET",
        ],
    }

    data = video._materialize_result(
        paths, "https://www.bilibili.com/video/BV1xx411c7mD", payload,
        include_frames=False, duration_ms=1,
    ).data

    assert data["diagnostics"] == [video._diagnostic("transcription", "dependency_missing")]
    public = repr(data)
    assert "INJECTED_SECRET" not in public
    assert "attacker.example" not in public
    assert "diagnostics" in data


def test_failed_worker_payload_gets_allowlisted_unknown_diagnostic_and_static_limitation(tmp_path):
    paths = Paths(tmp_path)
    payload = {
        "status": "failed", "title": "", "duration": 0,
        "transcript": {"source": "unavailable", "segments": []}, "frames": [],
        "limitations": ["raw traceback: C:/Users/alice/private.py COOKIESECRET"],
        "diagnostics": [{"stage": "worker", "code": "not-a-real-code"}],
    }

    data = video._materialize_result(
        paths, "https://www.bilibili.com/video/BV1xx411c7mD", payload,
        include_frames=False, duration_ms=1,
    ).data

    assert data["status"] == "failed"
    assert data["diagnostics"] == [video._diagnostic("worker", "unknown")]
    assert "COOKIESECRET" not in repr(data)
    assert "C:/Users/alice" not in repr(data)


def test_douyin_fresh_cookie_classification_uses_internal_code_and_fixed_notice(tmp_path):
    paths = Paths(tmp_path)
    payload = {
        "status": "failed", "title": "", "duration": 0,
        "transcript": {"source": "unavailable", "segments": []}, "frames": [],
        "limitations": ["private exception text must not be needed"],
        "diagnostics": [video._diagnostic("extraction", "fresh_cookies_required")],
    }

    data = video._materialize_result(
        paths, "https://www.douyin.com/video/7586265149888105765", payload,
        include_frames=False, duration_ms=1,
    ).data

    assert data["status"] == "unavailable"
    assert data["access_state"] == "fresh_session_cookie_required_by_platform"
    assert "不表示此视频必须登录或付费" in data["limitations"][0]
    assert data["diagnostics"] == [video._diagnostic("extraction", "fresh_cookies_required")]
    assert "private exception text" not in repr(data)



def test_run_validation_and_runtime_failures_expose_stable_chinese_diagnostics(tmp_path, monkeypatch):
    invalid = video.run({"url": "http://127.0.0.1/private"}, paths=Paths(tmp_path))
    assert invalid.data["status"] == "rejected"
    assert invalid.data["error_code"] == "blocked_host"
    assert invalid.data["diagnostics"][0]["stage"] == "network"

    monkeypatch.setattr(video, "_validate_url", lambda _url: "https://www.bilibili.com/video/BV1xx411c7mD")
    monkeypatch.setattr(video, "_resolve_runtime", lambda _root: tmp_path / "missing-python.exe")
    unavailable = video.run({"url": "https://www.bilibili.com/video/BV1xx411c7mD"}, paths=Paths(tmp_path))
    assert unavailable.data["status"] == "unavailable"
    assert unavailable.data["diagnostics"][0]["code"] == "runtime_unavailable"
    for item in invalid.data["diagnostics"] + unavailable.data["diagnostics"]:
        assert any("\u4e00" <= ch <= "\u9fff" for ch in item["message"])
        assert any("\u4e00" <= ch <= "\u9fff" for ch in item["suggestion"])


def test_diagnostic_stage_code_and_copy_are_allowlisted_and_chinese():
    cases = [
        ("validation", "validation_error"), ("runtime", "dependency_missing"),
        ("network", "network_error"), ("extraction", "extraction_failed"),
        ("transcription", "transcription_failed"), ("frame_extraction", "frame_extraction_failed"),
        ("resource", "resource_limit"), ("worker", "timeout"), ("worker", "subprocess_failed"),
    ]
    for stage, code in cases:
        diagnostic = video._diagnostic(stage, code)
        assert diagnostic["stage"] == stage
        assert diagnostic["code"] == code
        assert any("\u4e00" <= ch <= "\u9fff" for ch in diagnostic["message"])
        assert any("\u4e00" <= ch <= "\u9fff" for ch in diagnostic["suggestion"])
    assert video._diagnostic("attacker-stage", "network_error")["code"] == "unknown"


def test_douyin_fresh_cookie_is_classified_inside_worker_without_public_exception_text(tmp_path, monkeypatch):
    import types

    class FakeYoutubeDL:
        def __init__(self, _options): pass
        def __enter__(self): return self
        def __exit__(self, *_args): return False
        def extract_info(self, _url, download=True):
            raise RuntimeError("[Douyin] Fresh cookies (not necessarily logged in) are needed TOKEN_SECRET")

    fake_ytdlp = types.SimpleNamespace(
        YoutubeDL=FakeYoutubeDL,
        utils=types.SimpleNamespace(match_filter_func=lambda _filter: None),
    )
    monkeypatch.setitem(__import__("sys").modules, "yt_dlp", fake_ytdlp)
    try:
        video._worker_understand("https://www.douyin.com/video/1234567890", tmp_path,
                                 include_frames=False, ffmpeg=None)
    except video.VideoUnderstandingError as exc:
        assert exc.code == "fresh_cookies_required"
        assert "TOKEN_SECRET" not in str(exc)
    else:
        raise AssertionError("expected structured fresh-cookie classification")


def test_empty_asr_result_and_empty_frame_result_are_diagnosed_as_partial(tmp_path, monkeypatch):
    import types

    class FakeYoutubeDL:
        def __init__(self, _options): pass
        def __enter__(self): return self
        def __exit__(self, *_args): return False
        def extract_info(self, _url, download=True): return {"title": "safe", "duration": 10}

    monkeypatch.setitem(__import__("sys").modules, "yt_dlp", types.SimpleNamespace(
        YoutubeDL=FakeYoutubeDL, utils=types.SimpleNamespace(match_filter_func=lambda _filter: None)))
    monkeypatch.setattr(video, "_download_media", lambda _ytdlp, _url, _temp, _ffmpeg, *, media_kind: tmp_path / media_kind)
    monkeypatch.setattr(video, "_ffmpeg_audio", lambda *_args: b"wav")
    monkeypatch.setattr(video, "_transcribe", lambda *_args: [])
    monkeypatch.setattr(video, "_extract_frames", lambda *_args: [])

    payload = video._worker_understand("https://www.bilibili.com/video/BV1xx411c7mD", tmp_path,
                                       include_frames=True, ffmpeg=Path("ffmpeg.exe"))

    assert payload["status"] == "partial"
    assert {(item["stage"], item["code"]) for item in payload["diagnostics"]} == {
        ("transcription", "transcript_unavailable"), ("frame_extraction", "frame_extraction_failed")
    }


def test_known_network_exception_during_platform_extraction_has_network_code(tmp_path, monkeypatch):
    import types

    class FakeYoutubeDL:
        def __init__(self, _options): pass
        def __enter__(self): return self
        def __exit__(self, *_args): return False
        def extract_info(self, _url, download=True): raise ConnectionError("private endpoint details")

    monkeypatch.setitem(__import__("sys").modules, "yt_dlp", types.SimpleNamespace(
        YoutubeDL=FakeYoutubeDL, utils=types.SimpleNamespace(match_filter_func=lambda _filter: None)))
    try:
        video._worker_understand("https://www.bilibili.com/video/BV1xx411c7mD", tmp_path,
                                 include_frames=False, ffmpeg=None)
    except video.VideoUnderstandingError as exc:
        assert exc.code == "network_error"
        assert "private endpoint details" not in str(exc)
    else:
        raise AssertionError("expected network failure classification")


def test_frame_persistence_rejection_overrides_malicious_non_list_worker_diagnostics(tmp_path, monkeypatch):
    paths = Paths(tmp_path)
    monkeypatch.setattr(video, "_frame_record", lambda *_args, **_kwargs:
                       (_ for _ in ()).throw(video.VideoUnderstandingError("SECRET_PATH TOKEN", "storage_denied")))
    payload = {
        "status": "complete", "title": "safe", "duration": 4,
        "transcript": {"source": "subtitles", "segments": []}, "frames": [],
        "frame_bytes": [{"time_seconds": 1, "jpeg_b64": "eA=="}],
        "limitations": [], "diagnostics": "MALICIOUS_DIAGNOSTICS",
    }

    data = video._materialize_result(
        paths, "https://www.bilibili.com/video/BV1xx411c7mD", payload,
        include_frames=True, duration_ms=1,
    ).data

    assert data["status"] == "partial"
    assert data["diagnostics"] == [video._diagnostic("resource", "storage_denied")]
    assert "MALICIOUS_DIAGNOSTICS" not in repr(data)
    assert "SECRET_PATH" not in repr(data)


def test_asr_failure_limitation_is_not_mislabeled_as_frame_failure(tmp_path, monkeypatch):
    import types

    class FakeYoutubeDL:
        def __init__(self, _options): pass
        def __enter__(self): return self
        def __exit__(self, *_args): return False
        def extract_info(self, _url, download=True): return {"title": "safe", "duration": 10}

    monkeypatch.setitem(__import__("sys").modules, "yt_dlp", types.SimpleNamespace(
        YoutubeDL=FakeYoutubeDL, utils=types.SimpleNamespace(match_filter_func=lambda _filter: None)))
    monkeypatch.setattr(video, "_load_subtitle_segments", lambda *_args: [])
    monkeypatch.setattr(video, "_download_media", lambda *_args, **_kwargs: tmp_path / "audio")
    monkeypatch.setattr(video, "_ffmpeg_audio", lambda *_args: (_ for _ in ()).throw(RuntimeError("PRIVATE")))

    payload = video._worker_understand("https://www.bilibili.com/video/BV1xx411c7mD", tmp_path,
                                       include_frames=False, ffmpeg=Path("ffmpeg.exe"))

    assert payload["diagnostics"][0]["stage"] == "transcription"
    assert not any("frame" in limitation.casefold() for limitation in payload["limitations"])
    assert "PRIVATE" not in repr(payload)


def test_timeout_subprocess_and_resource_errors_map_without_echoing_exception_details():
    import subprocess

    timeout = video._safe_worker_error(subprocess.TimeoutExpired("C:/private/worker.exe", 123), "worker")
    child = video._safe_worker_error(subprocess.CalledProcessError(7, "C:/private/ffmpeg.exe"), "frame_extraction")
    resource = video._safe_worker_error(video.VideoUnderstandingError("TOKEN_SECRET", "resource_limit"), "resource")
    assert (timeout["stage"], timeout["code"]) == ("worker", "timeout")
    assert (child["stage"], child["code"]) == ("frame_extraction", "subprocess_failed")
    assert (resource["stage"], resource["code"]) == ("resource", "resource_limit")
    assert "private" not in repr([timeout, child, resource]).casefold()
    assert "TOKEN_SECRET" not in repr([timeout, child, resource])


def test_no_ffmpeg_has_stage_specific_transcription_and_frame_diagnostics(tmp_path, monkeypatch):
    import types

    class FakeYoutubeDL:
        def __init__(self, _options): pass
        def __enter__(self): return self
        def __exit__(self, *_args): return False
        def extract_info(self, _url, download=True): return {"title": "safe", "duration": 10}

    monkeypatch.setitem(__import__("sys").modules, "yt_dlp", types.SimpleNamespace(
        YoutubeDL=FakeYoutubeDL, utils=types.SimpleNamespace(match_filter_func=lambda _filter: None)))
    monkeypatch.setattr(video, "_load_subtitle_segments", lambda *_args: [])

    payload = video._worker_understand("https://www.bilibili.com/video/BV1xx411c7mD", tmp_path,
                                       include_frames=True, ffmpeg=None)

    assert payload["status"] == "partial"
    assert {(item["stage"], item["code"]) for item in payload["diagnostics"]} == {
        ("transcription", "ffmpeg_unavailable"), ("frame_extraction", "ffmpeg_unavailable")
    }
    assert all(any("\u4e00" <= ch <= "\u9fff" for ch in item["message"])
               for item in payload["diagnostics"])


def test_partial_frame_sample_set_is_marked_partial_with_frame_diagnostic(tmp_path, monkeypatch):
    import types

    class FakeYoutubeDL:
        def __init__(self, _options): pass
        def __enter__(self): return self
        def __exit__(self, *_args): return False
        def extract_info(self, _url, download=True): return {"title": "safe", "duration": 69}

    monkeypatch.setitem(__import__("sys").modules, "yt_dlp", types.SimpleNamespace(
        YoutubeDL=FakeYoutubeDL, utils=types.SimpleNamespace(match_filter_func=lambda _filter: None)))
    monkeypatch.setattr(video, "_load_subtitle_segments", lambda *_args: [{"start": 1, "text": "caption"}])
    monkeypatch.setattr(video, "_download_media", lambda *_args, **_kwargs: tmp_path / "video")
    monkeypatch.setattr(video, "_extract_frames", lambda *_args: [{"time_seconds": 10, "jpeg_b64": "eA=="}])

    payload = video._worker_understand("https://www.bilibili.com/video/BV1xx411c7mD", tmp_path,
                                       include_frames=True, ffmpeg=Path("ffmpeg.exe"))

    assert payload["status"] == "partial"
    assert any(item["stage"] == "frame_extraction" and item["code"] == "frame_extraction_failed"
               for item in payload["diagnostics"])


def test_cancelled_result_uses_cancelled_diagnostic_not_unknown():
    result = video._cancelled("internal detail must not be exposed")
    assert result.data["error_code"] == "cancelled"
    assert result.data["diagnostics"] == [video._diagnostic("worker", "cancelled")]
    assert "internal detail" not in repr(result.data)



def test_materialize_marks_partial_when_frame_payload_limit_discards_remaining_frames(tmp_path, monkeypatch):
    import base64

    paths = Paths(tmp_path)
    stored = []

    def persist(_paths, content, *, at_seconds, request_id):
        stored.append(len(content))
        return {"path": f"video-understanding/frame-{len(stored)}.jpg", "time_seconds": at_seconds,
                "sha256": "a" * 64, "bytes": len(content), "request_id": request_id}

    monkeypatch.setattr(video, "_frame_record", persist)
    encoded_frame = base64.b64encode(b"x" * 400_000).decode("ascii")
    payload = {
        "status": "complete", "title": "safe", "duration": 10,
        "transcript": {"source": "subtitles", "segments": []}, "frames": [],
        "frame_bytes": [{"time_seconds": i, "jpeg_b64": encoded_frame} for i in range(3)],
        "limitations": [], "diagnostics": "untrusted worker field",
    }

    data = video._materialize_result(
        paths, "https://www.bilibili.com/video/BV1xx411c7mD", payload,
        include_frames=True, duration_ms=1,
    ).data

    assert stored == [400_000, 400_000]
    assert data["status"] == "partial"
    assert data["diagnostics"] == [video._diagnostic("resource", "resource_limit")]
    assert data["error_code"] == "resource_limit"
    assert len(data["frames"]) == 2
    assert "untrusted worker field" not in repr(data)
