"""Bounded public-video understanding via isolated local dependencies."""
from __future__ import annotations

import base64
import hashlib
import ipaddress
import http.client
import ctypes
import threading
import math
import stat
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

_CORE_ROOT = Path(__file__).resolve().parents[2]
if str(_CORE_ROOT) not in sys.path:
    sys.path.insert(0, str(_CORE_ROOT))

from tools.schema import ToolResult, tool_ok

TOOL_NAME = "understand_video"
SANDBOX_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_RUNTIME = Path("data/video-understanding-runtime/.venv/Scripts/python.exe")
DEFAULT_FFMPEG = Path("data/video-understanding-runtime/bin/ffmpeg.exe")
DEFAULT_MODEL_DIR = Path("data/video-understanding-runtime/models/faster-whisper-base")
DEFAULT_MODEL_NAME = "base"
RUNTIME_ENV = "MY_AGENT_VIDEO_PYTHON"
FFMPEG_ENV = "MY_AGENT_FFMPEG"
MAX_WALL_SECONDS = 240
MAX_VIDEO_SECONDS = 3600
MAX_MEDIA_BYTES = 256 * 1024 * 1024
MAX_TEMP_BYTES = 768 * 1024 * 1024
MAX_TRANSCRIPT_CHARS = 100_000
MAX_SEGMENTS = 5000
MAX_FRAMES = 6
MAX_FRAME_BYTES = 500_000
MAX_FRAME_PAYLOAD_BYTES = 1_000_000
MAX_PERSISTED_BYTES = 100 * 1024 * 1024
MAX_REDIRECTS = 10
_DIAGNOSTIC_TEMPLATES = {
    "validation_error": ("输入不符合视频分析请求格式。", "请检查链接是否为受支持平台的公开单视频 HTTPS 地址，并确认选项类型正确。"),
    "invalid_url": ("无法安全解析视频链接。", "请从受支持的视频页面复制完整 HTTPS 链接后重试。"),
    "blocked_host": ("目标地址被视频网络安全策略拦截。", "请使用受支持平台的公开视频链接；不允许访问私有地址或非安全跳转目标。"),
    "network_error": ("无法安全连接视频平台，具体网络原因未知。", "请检查网络连接并稍后重试；未保留网络细节。"),
    "runtime_unavailable": ("隔离的视频运行环境不可用。", "请安装或修复已配置的隔离运行环境后重试。"),
    "dependency_missing": ("缺少必需的本地视频处理依赖。", "请在隔离运行环境中安装获准的依赖；不会改用宿主 Python。"),
    "ffmpeg_unavailable": ("未配置可用的本地 ffmpeg，因此无法执行此项媒体处理。", "请配置受信任的本地 ffmpeg 可执行文件后重试；不会自动下载或绕过此要求。"),
    "transcript_unavailable": ("本地转写未返回文本，具体原因未知。", "请确认媒体含有可识别语音，并检查本地模型及音频处理环境后重试。"),
    "process_isolation_unavailable": ("无法在所需的进程隔离条件下启动工作进程。", "请检查本机进程隔离支持后重试；未绕过隔离保护。"),
    "metadata_unavailable": ("平台未提供可用的视频元数据。", "请确认视频公开且平台受支持，然后稍后重试。"),
    "extraction_failed": ("无法提取视频信息，具体平台原因未知。", "请确认链接可公开访问并稍后重试；未保留平台原始错误。"),
    "fresh_cookies_required": ("抖音返回了需要新会话 cookie 的提示；工具未读取浏览器 cookie。", "请稍后重试或使用可公开访问的视频。请勿提供浏览器 cookie；该提示不能证明视频需要登录或付费。"),
    "download_failed": ("无法安全获取符合资源限制的媒体流。", "请稍后重试或改用其他受支持的公开视频；外部合并及不安全下载仍保持禁用。"),
    "transcription_failed": ("语音转写未能完成，具体本地原因未知。", "请检查本地语音模型和隔离依赖是否可用，然后重试。"),
    "model_missing": ("获准使用的本地语音模型不可用。", "请安装已配置的本地模型；自动下载模型处于禁用状态。"),
    "frame_extraction_failed": ("关键帧提取未能完成，具体本地原因未知。", "请检查已配置的本地 ffmpeg 及临时存储空间，然后重试。"),
    "media_processing_failed": ("本地媒体处理失败或返回了无效结果。", "请检查已配置的本地 ffmpeg，并使用受支持的视频重试。"),
    "resource_limit": ("处理因达到已配置的资源上限而停止。", "请改用时长或体积更小的视频，并确认临时目录及代理数据目录有足够空间。"),
    "storage_denied": ("工作区安全边界拒绝了关键帧写入。", "请检查已配置的代理数据目录；未绕过存储隔离。"),
    "storage_unavailable": ("安全的代理数据存储不可用。", "请检查代理数据目录配置和可用空间后重试。"),
    "storage_integrity_error": ("已保存的关键帧未通过完整性校验。", "请重新发起请求；未接受未通过校验的关键帧。"),
    "timeout": ("视频处理超过时间限制，已停止。", "请尝试较短的视频，或在设备负载较低时重试。"),
    "subprocess_failed": ("本地处理子进程失败；未对外提供其输出。", "请检查已配置的隔离运行环境和本地媒体工具，然后重试。"),
    "worker_failed": ("隔离工作进程失败，未返回有效结果。", "请检查本地视频运行环境后重试；未对外提供工作进程输出。"),
    "cancelled": ("视频处理已取消。", "如仍需分析此视频，请重新发起请求。"),
    "internal_error": ("请求因未预期的内部错误而安全停止。", "请重试一次；若问题持续，请反馈此结果，不要附加凭据或私人媒体。"),
    "unknown": ("操作未能完成，无法安全确定具体原因。", "请检查本地运行环境和网络后重试；没有可用的诊断编号或原始细节。"),
}
_DIAGNOSTIC_STAGE_CODES = {
    "validation": {"validation_error", "invalid_url"},
    "runtime": {"runtime_unavailable", "dependency_missing", "ffmpeg_unavailable", "process_isolation_unavailable"},
    "network": {"blocked_host", "network_error"},
    "extraction": {"metadata_unavailable", "extraction_failed", "fresh_cookies_required", "download_failed", "network_error", "blocked_host", "resource_limit"},
    "transcription": {"transcription_failed", "transcript_unavailable", "model_missing", "dependency_missing", "ffmpeg_unavailable", "media_processing_failed", "download_failed", "resource_limit", "timeout", "subprocess_failed"},
    "frame_extraction": {"frame_extraction_failed", "ffmpeg_unavailable", "media_processing_failed", "download_failed", "resource_limit", "timeout", "subprocess_failed"},
    "resource": {"resource_limit", "storage_denied", "storage_unavailable", "storage_integrity_error"},
    "worker": {"worker_failed", "internal_error", "timeout", "cancelled", "subprocess_failed", "unknown"},
}
# These suffixes are constrained to HTTPS/443 and public IPs by the worker guard.
_ALLOWED_HOST_SUFFIXES = (
    "bilibili.com", "biliapi.com", "biliapi.net", "hdslb.com", "b23.tv",
    "douyin.com", "iesdouyin.com", "douyincdn.com", "douyinvod.com",
    "douyinpic.com", "bytecdn.cn", "bytecdn.com", "byteimg.com",
    "bytedance.com", "bytedance.net", "bytedns1.com", "snssdk.com", "toutiao.com",
    "bilivideo.com", "bilivideo.cn", "bilivideo.net", "bilicdn1.com", "ibytedtos.com", "volces.com",
    "bdydns.com", "jomodns.com", "cdnhwc2.com",
)


def _diagnostic(stage: str, code: str) -> dict[str, str]:
    """Build diagnostics exclusively from fixed, public-safe templates."""
    if stage not in _DIAGNOSTIC_STAGE_CODES:
        stage, code = "worker", "unknown"
    elif code not in _DIAGNOSTIC_STAGE_CODES[stage]:
        code = "unknown"
    message, suggestion = _DIAGNOSTIC_TEMPLATES[code]
    return {"stage": stage, "code": code, "message": message, "suggestion": suggestion}


def _validated_diagnostics(payload: dict[str, Any], status: str) -> list[dict[str, str]]:
    raw = payload.get("diagnostics")
    safe: list[dict[str, str]] = []
    if type(raw) is list:
        for item in raw[:8]:
            if type(item) is not dict or set(item) != {"stage", "code", "message", "suggestion"}:
                continue
            if type(item.get("stage")) is not str or type(item.get("code")) is not str:
                continue
            canonical = _diagnostic(item["stage"], item["code"])
            if item == canonical and canonical not in safe:
                safe.append(canonical)
    if not safe and status in {"failed", "partial", "rejected", "unavailable", "cancelled"}:
        # Untrusted/missing worker diagnostics never become user-authored prose.
        safe.append(_diagnostic("worker", "unknown"))
    return safe


class VideoUnderstandingError(ValueError):
    def __init__(self, message: str, code: str = "video_unavailable") -> None:
        super().__init__(message)
        self.code = code


def run(arguments: dict[str, Any], *, paths: Any = None, cancel_event: Any = None) -> ToolResult:
    started = time.monotonic()
    try:
        if cancel_event is not None and cancel_event.is_set():
            return _cancelled("cancelled before validation or network access")
        if type(arguments) is not dict:
            raise VideoUnderstandingError("arguments must be an object", "validation_error")
        url = _validate_url(arguments.get("url"))
        include_frames = arguments.get("include_frames", False)
        if type(include_frames) is not bool:
            raise VideoUnderstandingError("include_frames must be a boolean", "validation_error")
        if paths is None or not isinstance(getattr(paths, "data", None), Path):
            return _unavailable(url, "safe agent data storage is not available", "storage_unavailable", "resource")
        runtime = _resolve_runtime(SANDBOX_ROOT)
        if not runtime.is_file():
            return _unavailable(url, "isolated video runtime is missing; no dependency was imported in the host Python", "runtime_unavailable", "runtime")
        # ASR is the normal no-caption fallback; resolve ffmpeg even when frames were not requested.
        ffmpeg = _resolve_ffmpeg(SANDBOX_ROOT)
        if include_frames and ffmpeg is None:
            return _unavailable(url, "include_frames requires an explicitly configured local ffmpeg.exe", "ffmpeg_unavailable", "runtime")
        temp_parent = Path(tempfile.gettempdir()).resolve()
        with tempfile.TemporaryDirectory(prefix="my-agent-video-") as raw_temp:
            temp_dir = Path(raw_temp).resolve()
            if not temp_dir.is_relative_to(temp_parent):
                raise VideoUnderstandingError("temporary directory escaped the system temp root", "storage_denied")
            command, kwargs = _worker_command(runtime, Path(__file__).resolve(), "understand", url, temp_dir,
                                              include_frames=include_frames, ffmpeg=ffmpeg)
            try:
                completed = _run_worker_process(command, kwargs, cancel_event=cancel_event, temp_dir=temp_dir)
            except WorkerCancelled:
                return _cancelled("cancelled; the worker process tree was terminated and temporary data will be removed")
            except subprocess.TimeoutExpired:
                return _failed(url, "processing exceeded the wall-clock limit; the worker process tree was terminated", "timeout", "worker")
            except VideoUnderstandingError as exc:
                return _failed(url, str(exc), exc.code, _stage_for_code(exc.code))
            if completed.returncode != 0:
                return _failed(url, "worker failed closed; no remote content was accepted", "worker_failed", "worker")
            try:
                payload = json.loads(completed.stdout.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                return _failed(url, "worker returned an invalid bounded result", "worker_failed", "worker")
            if type(payload) is not dict or len(completed.stdout) > 2_000_000:
                return _failed(url, "worker result exceeded the response limit", "resource_limit", "resource")
            return _materialize_result(paths, url, payload, include_frames=include_frames,
                                       duration_ms=int((time.monotonic() - started) * 1000))
    except VideoUnderstandingError as exc:
        diagnostic = _diagnostic(_stage_for_code(exc.code), exc.code)
        return tool_ok(TOOL_NAME, _public_result({"status": "rejected", "error": str(exc), "error_code": diagnostic["code"],
                                                  "diagnostics": [diagnostic]}),
                       duration_ms=int((time.monotonic() - started) * 1000))
    except Exception as exc:
        return _failed("", "request stopped safely", "internal_error", "worker")


def _cancelled(message: str) -> ToolResult:
    diagnostic = _diagnostic("worker", "cancelled")
    result = _public_result({"status": "cancelled", "title": "", "transcript": {"source": "unavailable", "segments": []},
                             "frames": [], "limitations": [], "diagnostics": [diagnostic]})
    result["error_code"] = "cancelled"
    return tool_ok(TOOL_NAME, result)


class WorkerCancelled(Exception):
    pass


def _validate_url(value: Any) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 4096:
        raise VideoUnderstandingError("url is required and must be at most 4096 characters", "validation_error")
    raw = value.strip()
    try:
        parsed = urlsplit(raw)
        host = (parsed.hostname or "").lower().rstrip(".")
        port = parsed.port
    except ValueError as exc:
        raise VideoUnderstandingError("url is malformed", "invalid_url") from exc
    if (parsed.scheme.lower() != "https" or not host or parsed.username is not None or parsed.password is not None
            or port not in (None, 443) or not _is_allowed_host(host) or not _is_single_video_path(host, parsed.path)):
        raise VideoUnderstandingError("only credential-free HTTPS single-video URLs on supported Bilibili or Douyin hosts are accepted", "blocked_host")
    return raw


def _is_single_video_path(host: str, path: str) -> bool:
    host = host.lower().rstrip(".")
    if host == "b23.tv" or host.endswith(".b23.tv") or host in {"v.douyin.com", "iesdouyin.com"}:
        return bool(re.fullmatch(r"/[A-Za-z0-9_-]{1,128}/?", path))
    if host.endswith("bilibili.com"):
        return bool(re.fullmatch(r"/(?:video/)?(?:BV[0-9A-Za-z]{10,}|av[0-9]{1,20})(?:/[^/]*)?/?", path, re.IGNORECASE))
    if host.endswith("douyin.com") or host.endswith("iesdouyin.com"):
        return bool(re.fullmatch(r"/video/[0-9]{8,24}/?", path))
    return False


def _is_allowed_host(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return False
    except ValueError:
        pass
    return any(host == suffix or host.endswith("." + suffix) for suffix in _ALLOWED_HOST_SUFFIXES)


def _resolve_public_host(host: str, port: int) -> list[str]:
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise VideoUnderstandingError("host could not be resolved safely", "blocked_host") from exc
    return list(dict.fromkeys(item[4][0] for item in infos))


def _assert_public_address(address: str) -> None:
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
            raise VideoUnderstandingError("IPv4-mapped IPv6 destinations are forbidden", "blocked_host")
    except VideoUnderstandingError:
        raise
    except ValueError as exc:
        raise VideoUnderstandingError("socket destination is not a numeric IP address", "blocked_host") from exc
    if not ip.is_global or ip.is_multicast or ip.is_unspecified or ip.is_loopback or ip.is_link_local or ip.is_reserved:
        raise VideoUnderstandingError("socket destination is not a public IP address", "blocked_host")


def _check_addresses(addresses: list[str]) -> list[str]:
    if not addresses:
        raise VideoUnderstandingError("host has no resolved addresses", "blocked_host")
    for address in addresses:
        _assert_public_address(address)
    return addresses


def _resolve_runtime(sandbox_root: Path) -> Path:
    configured = os.environ.get(RUNTIME_ENV, "").strip()
    candidate = Path(configured) if configured else sandbox_root / DEFAULT_RUNTIME
    if not candidate.is_absolute():
        raise VideoUnderstandingError(f"{RUNTIME_ENV} must be an absolute path", "runtime_unavailable")
    return candidate.resolve(strict=False)


def _resolve_ffmpeg(sandbox_root: Path) -> Path | None:
    configured = os.environ.get(FFMPEG_ENV, "").strip()
    candidate = Path(configured) if configured else sandbox_root / DEFAULT_FFMPEG
    if not candidate.is_absolute():
        return None
    resolved = candidate.resolve(strict=False)
    return resolved if resolved.is_file() and resolved.name.lower() in {"ffmpeg.exe", "ffmpeg"} else None


def _worker_command(runtime: Path, module_file: Path, mode: str, url: str, temp_dir: Path,
                    *, include_frames: bool = False, ffmpeg: Path | None = None) -> tuple[list[str], dict[str, Any]]:
    command = [str(runtime), "-I", "-X", "utf8", str(module_file), "--worker", "--mode", mode, "--url", url,
               "--temp-dir", str(temp_dir), "--include-frames", "1" if include_frames else "0"]
    if ffmpeg is not None:
        command.extend(["--ffmpeg", str(ffmpeg)])
    env = {key: value for key, value in os.environ.items() if key.upper() in {"SYSTEMROOT", "WINDIR", "TEMP", "TMP"}}
    # Deliberately omit proxy, credentials, Python path, browser, and user config variables.
    env["PYTHONNOUSERSITE"] = "1"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["NO_PROXY"] = "*"
    return command, {"stdout": subprocess.PIPE, "stderr": subprocess.PIPE, "timeout": MAX_WALL_SECONDS,
                     "shell": False, "cwd": str(module_file.parents[2]), "env": env,
                     "stdin": subprocess.DEVNULL, "close_fds": True,
                     "creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}


def _normalize_transcript(segments: list[dict[str, Any]], *, source: str, title: str, duration: float) -> dict[str, Any]:
    if source not in {"subtitles", "asr", "unavailable"}:
        raise VideoUnderstandingError("invalid transcript source", "worker_failed")
    cleaned: list[dict[str, Any]] = []
    total = 0
    if type(segments) is not list or len(segments) > MAX_SEGMENTS:
        raise VideoUnderstandingError("transcript segment count exceeded the limit", "resource_limit")
    for item in segments:
        if type(item) is not dict or type(item.get("text")) is not str or type(item.get("start")) not in (int, float):
            raise VideoUnderstandingError("invalid transcript segment", "worker_failed")
        start = float(item["start"])
        text = item["text"].strip()
        if start < 0 or start > duration or not text:
            raise VideoUnderstandingError("transcript timestamp is outside video duration", "worker_failed")
        text = text[:1000]
        total += len(text)
        if total > MAX_TRANSCRIPT_CHARS:
            break
        cleaned.append({"start": round(start, 3), "text": text})
    return {"text": "\n".join(item["text"] for item in cleaned), "source": source, "segments": cleaned,
            "time_source": "subtitle_timestamps" if source == "subtitles" else "asr_segment_timestamps" if source == "asr" else "none"}


def _classify_known_douyin_cookie_gate(url: str, payload: dict[str, Any]) -> dict[str, Any]:
    try:
        host = (urlsplit(url).hostname or "").lower().rstrip(".")
    except ValueError:
        return payload
    is_douyin = host == "douyin.com" or host.endswith(".douyin.com") or host == "iesdouyin.com" or host.endswith(".iesdouyin.com")
    diagnostics = _validated_diagnostics(payload, str(payload.get("status", "")))
    if not is_douyin or not any(item["code"] == "fresh_cookies_required" and item["stage"] == "extraction" for item in diagnostics):
        return payload
    normalized = dict(payload)
    normalized.update({
        "status": "unavailable",
        "access_state": "fresh_session_cookie_required_by_platform",
        "title": "",
        "transcript": {"source": "unavailable", "segments": []},
        "frames": [],
        "frame_bytes": [],
        "limitations": [
            "平台返回了需要新的会话 cookie 的提示；当前不会读取浏览器登录信息或绕过验证，因此未取得视频内容。该提示不表示此视频必须登录或付费。"
        ],
    })
    return normalized


def _public_result(payload: dict[str, Any]) -> dict[str, Any]:
    title = payload.get("title") if type(payload.get("title")) is str else ""
    title = title[:500]
    try:
        duration = float(payload.get("duration") or 0)
    except (TypeError, ValueError):
        duration = 0.0
    if not math.isfinite(duration):
        duration = 0.0
    duration = min(max(duration, 0.0), float(MAX_VIDEO_SECONDS))
    raw_transcript = payload.get("transcript") if type(payload.get("transcript")) is dict else {}
    try:
        transcript = _normalize_transcript(raw_transcript.get("segments", []),
                                           source=raw_transcript.get("source", "unavailable"), title=title, duration=duration)
    except VideoUnderstandingError:
        transcript = _normalize_transcript([], source="unavailable", title=title, duration=duration)
    frames = payload.get("frames") if type(payload.get("frames")) is list else []
    safe_frames = []
    for frame in frames[:MAX_FRAMES]:
        if (type(frame) is dict and type(frame.get("path")) is str and type(frame.get("time_seconds")) in (int, float)
                and type(frame.get("sha256")) is str and re.fullmatch(r"[a-f0-9]{64}", frame["sha256"])
                and type(frame.get("bytes")) is int and type(frame.get("request_id")) is str):
            safe_frames.append({"path": frame["path"][:500], "time_seconds": round(float(frame["time_seconds"]), 3),
                                "sha256": frame["sha256"], "bytes": frame["bytes"], "request_id": frame["request_id"]})
    status = str(payload.get("status", "unavailable"))[:40]
    known_limitations = {
        "No caption or speech transcript was available; the video description was not treated as video content.",
        "未能获取字幕或语音转写；未将视频简介当作视频内容。",
        "No captions were available; ASR was not run because explicit local ffmpeg is unavailable.",
        "Frames were requested but explicit local ffmpeg is unavailable.",
        "Local ASR completed but did not produce transcript segments.",
        "No key frames could be extracted from the local video stream.",
        "Frames are uniformly sampled snapshots, not a complete viewing of the video.",
        "平台返回了需要新的会话 cookie 的提示；当前不会读取浏览器登录信息或绕过验证，因此未取得视频内容。该提示不表示此视频必须登录或付费。",
    }
    raw_limitations = payload.get("limitations") if type(payload.get("limitations")) is list else []
    limitations = [item for item in raw_limitations[:12] if type(item) is str and item in known_limitations]
    diagnostics = _validated_diagnostics(payload, status)
    if status in {"failed", "partial", "rejected", "unavailable", "cancelled"} and not payload.get("access_state"):
        # Fixed templates replace worker-controlled exception prose.
        for item in diagnostics:
            if item["message"] not in limitations:
                limitations.append(item["message"])
    if not transcript["text"] and not payload.get("access_state"):
        limitations.append("未能获取字幕或语音转写；未将视频简介当作视频内容。")
    result = {"source": "bilibili_or_douyin", "status": status,
              "title": title, "duration_seconds": duration, "transcript": transcript, "frames": safe_frames,
              "limitations": limitations[:13], "diagnostics": diagnostics}
    if diagnostics and status in {"failed", "partial", "rejected", "unavailable", "cancelled"}:
        result["error_code"] = diagnostics[0]["code"]
    access_state = payload.get("access_state")
    if isinstance(access_state, str) and access_state:
        result["access_state"] = access_state[:80]
    return result


def _stage_for_code(code: str) -> str:
    if code in {"resource_limit", "storage_denied", "storage_unavailable", "storage_integrity_error"}:
        return "resource"
    for stage, codes in _DIAGNOSTIC_STAGE_CODES.items():
        if code in codes and stage != "worker":
            return stage
    return "worker"


def _unavailable(url: str, reason: str, code: str = "unknown", stage: str = "worker") -> ToolResult:
    data = _public_result({"status": "unavailable", "title": "", "transcript": {"source": "unavailable", "segments": []},
                           "frames": [], "limitations": [reason], "diagnostics": [_diagnostic(stage, code)]})
    return tool_ok(TOOL_NAME, data)


def _failed(url: str, message: str, code: str, stage: str | None = None) -> ToolResult:
    selected_stage = stage or _stage_for_code(code)
    diagnostic = _diagnostic(selected_stage, code)
    data = _public_result({"status": "failed", "title": "", "transcript": {"source": "unavailable", "segments": []},
                           "frames": [], "limitations": [message], "diagnostics": [diagnostic]})
    data["error_code"] = diagnostic["code"]
    return tool_ok(TOOL_NAME, data)


def _frame_record(paths: Any, content: bytes, *, at_seconds: float, request_id: str) -> dict[str, Any]:
    if not content or len(content) > MAX_FRAME_BYTES or at_seconds < 0:
        raise VideoUnderstandingError("frame exceeds size or timestamp limits", "resource_limit")
    data_root = Path(os.path.abspath(paths.data))
    if not data_root.exists():
        data_root.mkdir(parents=True, exist_ok=True)
    if data_root.is_symlink():
        raise VideoUnderstandingError("agent data root is a reparse point", "storage_denied")
    root = data_root / "video-understanding"
    if not root.is_relative_to(data_root):
        raise VideoUnderstandingError("frame storage escapes agent data", "storage_denied")
    _reject_reparse_chain(data_root, root)
    root.mkdir(parents=True, exist_ok=True)
    _reject_reparse_chain(data_root, root)
    used = sum(p.stat().st_size for p in root.glob("*.*") if p.is_file() and not p.is_symlink())
    if used + len(content) > MAX_PERSISTED_BYTES:
        raise VideoUnderstandingError("video frame storage quota is full", "resource_limit")
    target = root / f"{uuid.uuid4().hex}.jpg"
    digest = hashlib.sha256(content).hexdigest()
    try:
        with target.open("xb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        persisted = target.read_bytes()
        if len(persisted) != len(content) or hashlib.sha256(persisted).hexdigest() != digest:
            raise VideoUnderstandingError("persisted frame failed integrity revalidation", "storage_integrity_error")
    except Exception:
        target.unlink(missing_ok=True)
        raise
    return {"path": paths.to_agent_relative(target), "time_seconds": round(float(at_seconds), 3),
            "sha256": digest, "bytes": len(content), "request_id": request_id}


def _reject_reparse_chain(root: Path, target: Path) -> None:
    current = target
    while current != root:
        try:
            info = current.lstat()
        except FileNotFoundError:
            current = current.parent
            continue
        if current.is_symlink() or getattr(info, "st_file_attributes", 0) & getattr(__import__("stat"), "FILE_ATTRIBUTE_REPARSE_POINT", 0x400):
            raise VideoUnderstandingError("reparse points are not allowed in frame storage", "storage_denied")
        current = current.parent


def _materialize_result(paths: Any, url: str, payload: dict[str, Any], *, include_frames: bool, duration_ms: int) -> ToolResult:
    payload = _classify_known_douyin_cookie_gate(url, payload)
    raw_frames = payload.pop("frame_bytes", [])
    frames = []
    request_id = uuid.uuid4().hex
    consumed = 0
    persistence_diagnostics: list[dict[str, str]] = []
    if include_frames:
        for item in raw_frames[:MAX_FRAMES]:
            try:
                content = base64.b64decode(item["jpeg_b64"], validate=True)
                if consumed + len(content) > MAX_FRAME_PAYLOAD_BYTES:
                    persistence_diagnostics.append(_diagnostic("resource", "resource_limit"))
                    break
                frames.append(_frame_record(paths, content, at_seconds=float(item["time_seconds"]), request_id=request_id))
                consumed += len(content)
            except (KeyError, TypeError, ValueError, OSError, VideoUnderstandingError) as exc:
                if isinstance(exc, VideoUnderstandingError):
                    code = exc.code
                elif isinstance(exc, OSError):
                    code = "storage_denied"
                else:
                    code = "unknown"
                stage = "resource" if code in {"storage_denied", "storage_integrity_error", "resource_limit"} else "frame_extraction"
                persistence_diagnostics.append(_diagnostic(stage, code))
                continue
    payload["frames"] = frames
    if persistence_diagnostics:
        existing_diagnostics = payload.get("diagnostics")
        if type(existing_diagnostics) is not list:
            existing_diagnostics = []
        payload["diagnostics"] = (existing_diagnostics[:8] + persistence_diagnostics)[:8]
        if payload.get("status") == "complete":
            payload["status"] = "partial"
    result = _public_result(payload)
    result["request_id"] = request_id
    return tool_ok(TOOL_NAME, result, duration_ms=max(duration_ms, 0))


def _directory_size(root: Path) -> int:
    total = 0
    for path in root.rglob("*"):
        try:
            if path.is_file() and not path.is_symlink():
                total += path.stat().st_size
        except OSError:
            continue
        if total > MAX_TEMP_BYTES:
            return total
    return total


def _spawn_managed_worker(command: list[str], kwargs: dict[str, Any]):
    popen_kwargs = dict(kwargs)
    popen_kwargs.pop("timeout", None)
    popen_kwargs.pop("capture_output", None)
    popen_kwargs.pop("check", None)
    if os.name != "nt":
        process = subprocess.Popen(command, start_new_session=True, **popen_kwargs)
        return process, None
    # Start suspended, attach to a kill-on-close Job Object, then resume. If any
    # job operation is unavailable/fails, the child never executes worker code.
    job = _create_windows_kill_job()
    flags = int(popen_kwargs.pop("creationflags", 0)) | 0x00000004  # CREATE_SUSPENDED
    try:
        process = subprocess.Popen(command, creationflags=flags, **popen_kwargs)
        if not _assign_windows_job(job, process):
            process.kill()
            process.wait()
            raise VideoUnderstandingError("Windows process-tree containment could not be established", "process_isolation_unavailable")
        if not _resume_windows_process(process):
            _terminate_process_tree(process, job)
            process.wait()
            raise VideoUnderstandingError("Windows suspended worker could not be safely resumed", "process_isolation_unavailable")
        return process, job
    except Exception:
        _close_windows_job(job)
        raise


def _create_windows_kill_job():
    if os.name != "nt":
        return None
    from ctypes import wintypes
    class BasicLimit(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_longlong), ("PerJobUserTimeLimit", ctypes.c_longlong),
                    ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD), ("SchedulingClass", wintypes.DWORD)]
    class IoCounters(ctypes.Structure):
        _fields_ = [(name, ctypes.c_ulonglong) for name in ("ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                    "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]
    class ExtendedLimit(ctypes.Structure):
        _fields_ = [("BasicLimitInformation", BasicLimit), ("IoInfo", IoCounters),
                    ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
    kernel.SetInformationJobObject.restype = wintypes.BOOL
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL
    handle = kernel.CreateJobObjectW(None, None)
    if not handle:
        raise VideoUnderstandingError("Windows Job Object could not be created", "process_isolation_unavailable")
    info = ExtendedLimit()
    info.BasicLimitInformation.LimitFlags = 0x00002000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    ok = kernel.SetInformationJobObject(handle, 9, ctypes.byref(info), ctypes.sizeof(info))  # ExtendedLimitInformation
    if not ok:
        kernel.CloseHandle(handle)
        raise VideoUnderstandingError("Windows kill-on-close extended job policy could not be set", "process_isolation_unavailable")
    return handle


def _assign_windows_job(job: Any, process: subprocess.Popen) -> bool:
    if os.name != "nt" or not job:
        return os.name != "nt"
    return bool(ctypes.WinDLL("kernel32", use_last_error=True).AssignProcessToJobObject(job, int(process._handle)))


def _resume_windows_process(process: subprocess.Popen) -> bool:
    if os.name != "nt":
        return True
    status = ctypes.WinDLL("ntdll").NtResumeProcess(int(process._handle))
    return status == 0


def _terminate_process_tree(process: subprocess.Popen, job: Any) -> None:
    if os.name == "nt":
        if job:
            ctypes.WinDLL("kernel32", use_last_error=True).TerminateJobObject(job, 1)
        else:
            process.kill()
    else:
        import signal
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except (OSError, ProcessLookupError):
            process.kill()


def _close_windows_job(job: Any) -> None:
    if os.name == "nt" and job:
        ctypes.WinDLL("kernel32", use_last_error=True).CloseHandle(job)


def _run_worker_process(command: list[str], kwargs: dict[str, Any], *, cancel_event: Any, temp_dir: Path):
    if cancel_event is not None and cancel_event.is_set():
        raise WorkerCancelled()
    timeout = min(float(kwargs.get("timeout", MAX_WALL_SECONDS)), MAX_WALL_SECONDS)
    started = time.monotonic()
    process, job = _spawn_managed_worker(command, kwargs)
    try:
        while True:
            if cancel_event is not None and cancel_event.is_set():
                _terminate_process_tree(process, job)
                process.communicate()
                raise WorkerCancelled()
            if _directory_size(temp_dir) > MAX_TEMP_BYTES:
                _terminate_process_tree(process, job)
                process.communicate()
                raise VideoUnderstandingError("temporary media exceeded the 768 MiB disk limit", "resource_limit")
            remaining = timeout - (time.monotonic() - started)
            if remaining <= 0:
                _terminate_process_tree(process, job)
                process.communicate()
                raise subprocess.TimeoutExpired(command, timeout)
            try:
                stdout, stderr = process.communicate(timeout=min(0.2, remaining))
                return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)
            except subprocess.TimeoutExpired:
                continue
    finally:
        if process.poll() is None:
            _terminate_process_tree(process, job)
            process.communicate()
        _close_windows_job(job)


def _safe_worker_error(exc: Exception, stage: str = "worker") -> dict[str, str]:
    """Classify an exception without serializing its message, repr, cause, or traceback."""
    if isinstance(exc, VideoUnderstandingError):
        code = exc.code
    elif isinstance(exc, subprocess.TimeoutExpired):
        code = "timeout"
    elif isinstance(exc, subprocess.SubprocessError):
        code = "subprocess_failed"
    elif isinstance(exc, ImportError):
        code = "dependency_missing"
    elif isinstance(exc, (ConnectionError, socket.gaierror, http.client.HTTPException)):
        code = "network_error"
    else:
        code = "unknown"
    return _diagnostic(stage, code)


def _emit_worker_json(payload: dict[str, Any], *, stream: Any = None) -> None:
    """Write exactly one UTF-8 JSON line; bypass Windows console code pages."""
    target = stream if stream is not None else sys.stdout
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"
    binary = getattr(target, "buffer", None)
    if binary is not None:
        binary.write(encoded)
        binary.flush()
    else:
        target.write(encoded.decode("utf-8"))
        target.flush()


def _worker_main(argv: list[str]) -> int:
    import argparse
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--worker", action="store_true")
    parser.add_argument("--mode", choices=("understand",), required=True)
    parser.add_argument("--url", required=True)
    parser.add_argument("--temp-dir", required=True)
    parser.add_argument("--include-frames", choices=("0", "1"), required=True)
    parser.add_argument("--ffmpeg")
    args = parser.parse_args(argv)
    try:
        _install_worker_network_policy()
        payload = _worker_understand(args.url, Path(args.temp_dir), include_frames=args.include_frames == "1",
                                     ffmpeg=Path(args.ffmpeg) if args.ffmpeg else None)
        _emit_worker_json(payload)
        return 0
    except Exception as exc:
        diagnostic = _safe_worker_error(exc, _stage_for_code(exc.code) if isinstance(exc, VideoUnderstandingError) else "worker")
        _emit_worker_json({"status": "failed", "title": "", "duration": 0,
                           "transcript": {"source": "unavailable", "segments": []}, "frames": [],
                           "limitations": [], "diagnostics": [diagnostic]})
        return 0


_ORIGINAL_GETADDRINFO = socket.getaddrinfo
_NETWORK_ALLOWED_IPS: set[str] = set()
_ORIGINAL_HTTP_CONNECT = http.client.HTTPConnection.connect
FAKE_IP_NETWORK = ipaddress.ip_network("198.18.0.0/15")
DOH_ENDPOINT_HOST = "dns.alidns.com"
DOH_BOOTSTRAP_IPS = ("223.5.5.5", "223.6.6.6")
_DOH_STATE = threading.local()


def _resolve_worker_addresses(host: str, resolver=None) -> list[str]:
    normalized = host.lower().rstrip(".")
    if not _is_allowed_host(normalized):
        raise VideoUnderstandingError("network policy rejected a non-platform hostname", "blocked_host")
    resolver = resolver or _ORIGINAL_GETADDRINFO
    try:
        infos = resolver(normalized, 443, type=socket.SOCK_STREAM)
        if infos and isinstance(infos[0], tuple):
            addresses = list(dict.fromkeys(item[4][0] for item in infos))
        else:
            addresses = list(dict.fromkeys(infos or []))
    except OSError:
        addresses = []
    if not addresses:
        # A configured, fixed-IP DoH endpoint is the only fallback when the
        # system resolver is intercepted or gives no answer; no local IP is used.
        return _check_addresses(_query_doh_public(normalized))
    normalized_ips = [str(ipaddress.ip_address(str(a).split("%", 1)[0])) for a in addresses]
    if all(ipaddress.ip_address(a) in FAKE_IP_NETWORK for a in normalized_ips):
        return _check_addresses(_query_doh_public(normalized))
    # Mixed fake/real or any private answer is suspicious; never choose the public subset.
    return _check_addresses(normalized_ips)


def _valid_dns_name(name: str) -> bool:
    if not isinstance(name, str) or len(name) > 253 or "." not in name:
        return False
    try:
        ipaddress.ip_address(name)
        return False
    except ValueError:
        pass
    labels = name.rstrip(".").split(".")
    return all(0 < len(label) <= 63 and re.fullmatch(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?", label) for label in labels)


def _query_doh_public(host: str) -> list[str]:
    """Resolve A/AAAA via pinned Alibaba DoH; TLS SNI/certificate verify dns.alidns.com."""
    import ssl
    from http.client import HTTPResponse
    from urllib.parse import urlencode
    normalized = host.lower().rstrip(".")
    if not _is_allowed_host(normalized):
        raise VideoUnderstandingError("DoH query host is outside supported platform/CDN domains", "blocked_host")
    context = ssl.create_default_context()
    found: list[str] = []
    for qtype in ("A", "AAAA"):
        response_payload = None
        last_error: Exception | None = None
        for bootstrap in DOH_BOOTSTRAP_IPS:
            _assert_public_address(bootstrap)
            raw = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            tls = None
            try:
                raw.settimeout(5.0)
                _DOH_STATE.active = True
                raw.connect((bootstrap, 443))
                _DOH_STATE.active = False
                tls = context.wrap_socket(raw, server_hostname=DOH_ENDPOINT_HOST)
                query = urlencode({"name": normalized, "type": qtype})
                request = (f"GET /resolve?{query} HTTP/1.1\r\n"
                           f"Host: {DOH_ENDPOINT_HOST}\r\n"
                           "Accept: application/dns-json\r\n"
                           "User-Agent: my-agent-video/1.0\r\n"
                           "Connection: close\r\n\r\n").encode("ascii")
                tls.sendall(request)
                http_response = HTTPResponse(tls)
                http_response.begin()
                if http_response.status != 200 or http_response.getheader("Location"):
                    raise VideoUnderstandingError("pinned DoH endpoint returned non-200 or redirect", "blocked_host")
                length = http_response.getheader("Content-Length")
                if length and int(length) > 16_384:
                    raise VideoUnderstandingError("DoH response exceeded the limit", "resource_limit")
                body = http_response.read(16_385)
                if len(body) > 16_384:
                    raise VideoUnderstandingError("DoH response exceeded the limit", "resource_limit")
                response_payload = json.loads(body.decode("utf-8"))
                break
            except (OSError, ValueError, ssl.SSLError, json.JSONDecodeError) as exc:
                last_error = exc
            finally:
                _DOH_STATE.active = False
                try:
                    (tls or raw).close()
                except OSError:
                    pass
        if response_payload is None:
            raise VideoUnderstandingError("pinned DoH bootstrap/TLS request failed", "blocked_host") from last_error
        if type(response_payload) is not dict or response_payload.get("Status") != 0:
            raise VideoUnderstandingError("DoH response did not contain a valid DNS status", "blocked_host")
        question = response_payload.get("Question")
        expected_type = 1 if qtype == "A" else 28
        if (type(question) is not dict or str(question.get("name", "")).rstrip(".").lower() != normalized
                or question.get("type") != expected_type):
            raise VideoUnderstandingError("DoH question name/type did not match the requested A/AAAA query", "blocked_host")
        answers = response_payload.get("Answer", [])
        if type(answers) is not list or len(answers) > 128:
            raise VideoUnderstandingError("DoH answer section is malformed", "blocked_host")
        # Follow only in-answer CNAMEs rooted at the requested host and only
        # through approved platform/CDN suffixes. Never accept unrelated A/AAAA.
        owners = {normalized}
        changed = True
        while changed:
            changed = False
            for answer in answers:
                if type(answer) is not dict or answer.get("type") != 5:
                    continue
                answer_name = str(answer.get("name", "")).rstrip(".").lower()
                target = str(answer.get("data", "")).rstrip(".").lower()
                if answer_name in owners and _valid_dns_name(target) and target not in owners and len(owners) < 12:
                    owners.add(target)
                    changed = True
        for answer in answers:
            if type(answer) is not dict or answer.get("type") != expected_type:
                continue
            answer_name = str(answer.get("name", "")).rstrip(".").lower()
            if answer_name not in owners:
                continue
            value = answer.get("data")
            try:
                address = ipaddress.ip_address(value)
            except (TypeError, ValueError) as exc:
                raise VideoUnderstandingError("DoH returned a malformed A/AAAA address", "blocked_host") from exc
            if (qtype == "A" and address.version != 4) or (qtype == "AAAA" and address.version != 6):
                raise VideoUnderstandingError("DoH returned an address with the wrong record type", "blocked_host")
            _assert_public_address(str(address))
            found.append(str(address))
    if not found:
        raise VideoUnderstandingError(f"pinned DoH returned no valid public A/AAAA records for {normalized}", "blocked_host")
    return _check_addresses(list(dict.fromkeys(found)))


def _install_worker_network_policy() -> None:
    """Guard every Python socket resolution/connect used by yt-dlp's urllib backend."""
    import importlib.abc
    # Third-party native HTTP stacks can bypass socket.socket.connect; refuse them.
    class DenyCurlCffi(importlib.abc.MetaPathFinder):
        def find_spec(self, fullname, path=None, target=None):
            if fullname == "curl_cffi" or fullname.startswith("curl_cffi."):
                raise ImportError("curl_cffi network backend is disabled by video egress policy")
            return None
    sys.meta_path.insert(0, DenyCurlCffi())
    class DenyNativeCurl(importlib.abc.MetaPathFinder):
        def find_spec(self, fullname, path=None, target=None):
            if fullname == "pycurl" or fullname.startswith("pycurl."):
                raise ImportError("pycurl network backend is disabled by video egress policy")
            return None
    sys.meta_path.insert(0, DenyNativeCurl())
    original = _ORIGINAL_GETADDRINFO
    def guarded_getaddrinfo(host, port, *args, **kwargs):
        if type(host) is not str or not _is_allowed_host(host.lower().rstrip(".")) or port not in (443, "https"):
            raise OSError("network policy rejected non-HTTPS or non-platform host")
        addresses = _resolve_worker_addresses(host, original)
        _NETWORK_ALLOWED_IPS.update(addresses)
        result = []
        for address in addresses:
            numeric_infos = original(address, 443, *args, **kwargs)
            result.extend(numeric_infos)
        return result
    socket.getaddrinfo = guarded_getaddrinfo
    original_connect = socket.socket.connect
    original_connect_ex = socket.socket.connect_ex
    def guarded_connect(sock, address):
        _guard_socket_destination(sock, address)
        return original_connect(sock, address)
    def guarded_connect_ex(sock, address):
        _guard_socket_destination(sock, address)
        return original_connect_ex(sock, address)
    socket.socket.connect = guarded_connect
    socket.socket.connect_ex = guarded_connect_ex
    def deny_datagram(*_args, **_kwargs):
        raise OSError("network policy blocks UDP and non-HTTP transports")
    socket.socket.sendto = deny_datagram
    if hasattr(socket.socket, "sendmsg"):
        socket.socket.sendmsg = deny_datagram
    # Reject clear-text HTTP even when it attempts to reuse the TLS port.
    def guarded_http_connect(connection):
        if isinstance(connection, http.client.HTTPSConnection):
            return _ORIGINAL_HTTP_CONNECT(connection)
        raise OSError("network policy requires HTTPS")
    http.client.HTTPConnection.connect = guarded_http_connect
    # HTTP libraries must use the controlled default urllib backend; no proxy env is honored.
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        os.environ.pop(name, None)
    os.environ["NO_PROXY"] = "*"


def _guard_socket_destination(sock: socket.socket, address: Any) -> None:
    if sock.family not in (socket.AF_INET, socket.AF_INET6) or sock.type & socket.SOCK_STREAM != socket.SOCK_STREAM:
        raise OSError("network policy permits only TCP over HTTPS")
    if not isinstance(address, tuple) or len(address) < 2 or address[1] != 443:
        raise OSError("network policy permits only port 443")
    ip = str(ipaddress.ip_address(str(address[0]).split("%", 1)[0]))
    _assert_public_address(ip)
    if getattr(_DOH_STATE, "active", False) and ip in DOH_BOOTSTRAP_IPS:
        return
    if ip not in _NETWORK_ALLOWED_IPS:
        raise OSError("network policy rejected an unverified DNS destination")


def _metadata_download_options(temp_dir: Path) -> dict[str, Any]:
    return {"quiet": True, "no_warnings": True, "noprogress": True, "ignoreconfig": True,
            "plugin_dirs": [], "cookiesfrombrowser": None, "cookiefile": None, "usenetrc": False,
            "proxy": "", "enable_file_urls": False, "cachedir": False, "noplaylist": True,
            "socket_timeout": 12, "retries": 1, "extractor_retries": 1, "fragment_retries": 1,
            "max_filesize": MAX_MEDIA_BYTES, "allowed_extractors": ["Bilibili", "Douyin"],
            "format": "bestaudio/best", "outtmpl": str(temp_dir / "media.%(ext)s"),
            "progress_hooks": [_bounded_download_hook], "writesubtitles": True,
            "writeautomaticsub": True, "subtitleslangs": ["zh-Hans", "zh-CN", "zh", "zh-Hant", "en"],
            "subtitlesformat": "vtt/best", "skip_download": True, "overwrites": False}


def _worker_understand(url: str, temp_dir: Path, *, include_frames: bool, ffmpeg: Path | None) -> dict[str, Any]:
    # Re-validate under the worker guard; never trust a parent-serialized URL blindly.
    parsed = urlsplit(url)
    if parsed.scheme != "https" or not parsed.hostname or not _is_allowed_host(parsed.hostname.lower()):
        raise VideoUnderstandingError("worker URL rejected", "blocked_host")
    try:
        import yt_dlp
    except ImportError as exc:
        raise VideoUnderstandingError("yt-dlp is not installed in the isolated runtime", "dependency_missing") from exc
    temp_dir.mkdir(parents=True, exist_ok=True)
    opts = _metadata_download_options(temp_dir)
    opts["match_filter"] = yt_dlp.utils.match_filter_func("!is_live")
    with yt_dlp.YoutubeDL(opts) as ydl:
        try:
            info = ydl.extract_info(url, download=True)
        except Exception as exc:
            text = str(exc).casefold()
            is_douyin = parsed.hostname.lower().rstrip(".").endswith(("douyin.com", "iesdouyin.com"))
            if is_douyin and "fresh cookies" in text and ("needed" in text or "required" in text):
                raise VideoUnderstandingError("known Douyin fresh-cookie gate", "fresh_cookies_required") from None
            if isinstance(exc, (ConnectionError, socket.gaierror, http.client.HTTPException, TimeoutError)):
                raise VideoUnderstandingError("video platform network request failed", "network_error") from None
            raise VideoUnderstandingError("video extraction failed", "extraction_failed") from None
    if not isinstance(info, dict):
        raise VideoUnderstandingError("platform returned no video metadata", "metadata_unavailable")
    duration = float(info.get("duration") or 0)
    if duration <= 0 or duration > MAX_VIDEO_SECONDS:
        raise VideoUnderstandingError("video duration is missing or exceeds the one-hour limit", "resource_limit")
    title = str(info.get("title") or "")[:500]
    segments = _load_subtitle_segments(temp_dir, duration)
    transcript_source = "subtitles" if segments else "unavailable"
    frame_bytes: list[dict[str, Any]] = []
    limitations: list[str] = []
    diagnostics: list[dict[str, str]] = []
    if not segments:
        if ffmpeg is None:
            diagnostic = _diagnostic("transcription", "ffmpeg_unavailable")
            diagnostics.append(diagnostic)
            limitations.append(diagnostic["message"])
        else:
            try:
                audio_path = _download_media(yt_dlp, url, temp_dir, ffmpeg, media_kind="audio")
                audio_wav = _ffmpeg_audio(ffmpeg, audio_path, duration)
                segments = _transcribe(audio_wav, duration, temp_dir)
                transcript_source = "asr" if segments else "unavailable"
                if not segments:
                    diagnostic = _diagnostic("transcription", "transcript_unavailable")
                    diagnostics.append(diagnostic)
                    limitations.append(diagnostic["message"])
            except Exception as exc:
                diagnostic = _safe_worker_error(exc, "transcription")
                diagnostics.append(diagnostic)
                limitations.append(diagnostic["message"])
    frame_sampling_incomplete = False
    if include_frames:
        if ffmpeg is None:
            diagnostic = _diagnostic("frame_extraction", "ffmpeg_unavailable")
            diagnostics.append(diagnostic)
            limitations.append(diagnostic["message"])
        else:
            try:
                video_path = _download_media(yt_dlp, url, temp_dir, ffmpeg, media_kind="video")
                frame_bytes = _extract_frames(ffmpeg, video_path, duration)
                expected_frames = _frame_sample_count(duration)
                if len(frame_bytes) < expected_frames:
                    frame_sampling_incomplete = True
                    diagnostic = _diagnostic("frame_extraction", "frame_extraction_failed")
                    diagnostics.append(diagnostic)
                    limitations.append(diagnostic["message"])
            except Exception as exc:
                diagnostic = _safe_worker_error(exc, "frame_extraction")
                diagnostics.append(diagnostic)
                limitations.append(diagnostic["message"])
    if include_frames:
        limitations.append("Frames are uniformly sampled snapshots, not a complete viewing of the video.")
    is_partial = transcript_source == "unavailable" or (include_frames and (not frame_bytes or frame_sampling_incomplete))
    return {"status": "partial" if is_partial else "complete", "title": title,
            "duration": duration, "transcript": {"source": transcript_source, "segments": segments},
            "frames": [], "frame_bytes": frame_bytes, "limitations": limitations, "diagnostics": diagnostics}


def _bounded_download_hook(status: dict[str, Any]) -> None:
    if type(status) is dict and (status.get("downloaded_bytes", 0) > MAX_MEDIA_BYTES
                                 or status.get("total_bytes", 0) > MAX_MEDIA_BYTES
                                 or status.get("total_bytes_estimate", 0) > MAX_MEDIA_BYTES):
        raise VideoUnderstandingError("media download exceeded the 256 MiB limit", "resource_limit")


def _safe_media_download_options(temp_dir: Path, *, ffmpeg: Path | None, media_kind: str) -> dict[str, Any]:
    if media_kind == "audio":
        format_selector = "bestaudio[ext=m4a]/bestaudio[ext=mp4]/bestaudio[ext=webm]/bestaudio[ext=m4s]"
        output_prefix = "audio"
    elif media_kind == "video":
        format_selector = "bestvideo[height<=720][ext=mp4]/bestvideo[height<=720][ext=webm]/bestvideo[height<=720][ext=m4s]"
        output_prefix = "video"
    else:
        raise VideoUnderstandingError("media_kind must be audio or video", "validation_error")
    # Each invocation downloads exactly one native stream. ffmpeg is never
    # passed to yt-dlp; no merge/postprocessor/external downloader is allowed.
    return {"quiet": True, "no_warnings": True, "noprogress": True, "ignoreconfig": True,
            "plugin_dirs": [], "cookiesfrombrowser": None, "cookiefile": None, "usenetrc": False,
            "proxy": "", "enable_file_urls": False, "cachedir": False, "noplaylist": True,
            "socket_timeout": 12, "retries": 1, "fragment_retries": 1, "max_filesize": MAX_MEDIA_BYTES,
            "format": format_selector, "outtmpl": str(temp_dir / f"{output_prefix}.%(ext)s"),
            "external_downloader": None, "postprocessors": [], "hls_prefer_native": True,
            "fixup": "never", "overwrites": False, "progress_hooks": [_bounded_download_hook]}


def _download_media(yt_dlp: Any, url: str, temp_dir: Path, ffmpeg: Path, *, media_kind: str) -> Path:
    opts = _safe_media_download_options(temp_dir, ffmpeg=ffmpeg, media_kind=media_kind)
    with yt_dlp.YoutubeDL(opts) as ydl:
        ydl.download([url])
    prefix = "audio" if media_kind == "audio" else "video"
    candidates = [p for p in temp_dir.glob(f"{prefix}.*") if p.is_file() and p.stat().st_size <= MAX_MEDIA_BYTES]
    if len(candidates) != 1:
        raise VideoUnderstandingError(f"native {media_kind} downloader did not produce one bounded stream; external merging is disabled", "download_failed")
    _media_bytes_and_demuxer(candidates[0])
    return candidates[0]


def _load_subtitle_segments(temp_dir: Path, duration: float) -> list[dict[str, Any]]:
    candidates = sorted(temp_dir.glob("*.vtt"))
    if not candidates:
        return []
    if candidates[0].stat().st_size > 5_000_000:
        raise VideoUnderstandingError("subtitle file exceeded the size limit", "resource_limit")
    text = candidates[0].read_text(encoding="utf-8-sig", errors="replace")
    segments = []
    for block in re.split(r"\n\s*\n", text):
        match = re.search(r"(?m)^(\d{2}:)?(\d{2}):(\d{2})[.,](\d{3})\s+-->\s+", block)
        if not match:
            continue
        start = ((int(match.group(1)[:-1]) if match.group(1) else 0) * 3600 + int(match.group(2)) * 60
                 + int(match.group(3)) + int(match.group(4)) / 1000)
        caption = " ".join(line.strip() for line in block[match.end():].splitlines() if line.strip() and not line.startswith("NOTE"))
        caption = re.sub(r"<[^>]{0,200}>", "", caption).strip()
        if caption and start <= duration:
            segments.append({"start": start, "text": caption[:1000]})
        if len(segments) >= MAX_SEGMENTS:
            break
    return segments


def _media_bytes_and_demuxer(media: Path | bytes) -> tuple[bytes, str]:
    if isinstance(media, Path):
        if media.stat().st_size <= 0 or media.stat().st_size > MAX_MEDIA_BYTES:
            raise VideoUnderstandingError("local media is empty or exceeds the size limit", "resource_limit")
        data = media.read_bytes()
    elif type(media) is bytes and 0 < len(media) <= MAX_MEDIA_BYTES:
        data = media
    else:
        raise VideoUnderstandingError("local media is empty or exceeds the size limit", "resource_limit")
    # Force a narrow container demuxer and reject playlists/text before ffmpeg sees them.
    if len(data) >= 12 and data[4:8] in {b"ftyp", b"styp", b"moov"}:
        return data, "mp4"
    if data.startswith(b"\x1aE\xdf\xa3"):
        return data, "matroska"
    raise VideoUnderstandingError("downloaded content is not a supported MP4/WebM media container", "unsafe_container")


def _ffmpeg_audio(ffmpeg: Path, media: Path | bytes, duration: float) -> bytes:
    data, demuxer = _media_bytes_and_demuxer(media)
    result = subprocess.run([str(ffmpeg), "-nostdin", "-v", "error", "-protocol_whitelist", "pipe",
                             "-f", demuxer, "-i", "pipe:0", "-vn", "-ac", "1", "-ar", "16000",
                             "-t", str(min(duration, MAX_VIDEO_SECONDS)), "-f", "wav", "pipe:1"],
                           input=data, capture_output=True, timeout=90, check=False, shell=False,
                           env=_local_process_env(), creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if result.returncode or len(result.stdout) > 16000 * 2 * MAX_VIDEO_SECONDS + 100_000:
        raise VideoUnderstandingError("local audio conversion failed or exceeded the size limit", "media_processing_failed")
    return result.stdout


def _write_asr_input(temp_dir: Path, wav: bytes) -> Path:
    if not wav or len(wav) > 16000 * 2 * MAX_VIDEO_SECONDS + 100_000:
        raise VideoUnderstandingError("ASR audio is empty or exceeds the size limit", "resource_limit")
    temp_dir.mkdir(parents=True, exist_ok=True)
    target = temp_dir / f"asr-{uuid.uuid4().hex}.wav"
    with target.open("xb") as stream:
        stream.write(wav)
        stream.flush()
        os.fsync(stream.fileno())
    return target


def _transcribe(wav: bytes, duration: float, temp_dir: Path) -> list[dict[str, Any]]:
    model_dir = SANDBOX_ROOT / DEFAULT_MODEL_DIR
    if not model_dir.is_dir() or model_dir.is_symlink():
        raise VideoUnderstandingError("local multilingual base model is missing; automatic model downloads are disabled", "model_missing")
    try:
        from faster_whisper import WhisperModel
    except ImportError as exc:
        raise VideoUnderstandingError("faster-whisper is missing from the isolated runtime", "dependency_missing") from exc
    audio_path = _write_asr_input(temp_dir, wav)
    try:
        model = WhisperModel(str(model_dir), device="cpu", compute_type="int8", local_files_only=True)
        segments_iter, _info = model.transcribe(str(audio_path), beam_size=1, vad_filter=True, language=None)
        results = []
        for item in segments_iter:
            start = float(item.start)
            if start > duration:
                break
            results.append({"start": start, "text": str(item.text)[:1000]})
            if len(results) >= MAX_SEGMENTS:
                break
        return results
    finally:
        audio_path.unlink(missing_ok=True)


def _frame_sample_count(duration: float) -> int:
    count = min(MAX_FRAMES, max(3, math.ceil(duration / 30.0)))
    return len(set(round(duration * (i + 1) / (count + 1), 3) for i in range(count)))


def _extract_frames(ffmpeg: Path, media: Path, duration: float) -> list[dict[str, Any]]:
    data, demuxer = _media_bytes_and_demuxer(media)
    count = min(MAX_FRAMES, max(3, math.ceil(duration / 30.0)))
    times = sorted(set(round(duration * (i + 1) / (count + 1), 3) for i in range(count)))
    result = []
    for at in times:
        proc = subprocess.run([str(ffmpeg), "-nostdin", "-v", "error", "-protocol_whitelist", "pipe",
                               "-f", demuxer, "-i", "pipe:0", "-ss", str(at), "-frames:v", "1",
                               "-vf", "scale=640:-2", "-q:v", "5", "-f", "image2pipe", "-vcodec", "mjpeg", "pipe:1"],
                              input=data, capture_output=True, timeout=20, check=False, shell=False,
                              env=_local_process_env(), creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if proc.returncode == 0 and 0 < len(proc.stdout) <= MAX_FRAME_BYTES:
            if sum(len(base64.b64decode(item["jpeg_b64"])) for item in result) + len(proc.stdout) > MAX_FRAME_PAYLOAD_BYTES:
                break
            result.append({"time_seconds": at, "jpeg_b64": base64.b64encode(proc.stdout).decode("ascii")})
    return result


def _local_process_env() -> dict[str, str]:
    return {key: value for key, value in os.environ.items() if key.upper() in {"SYSTEMROOT", "WINDIR", "TEMP", "TMP"}}


if __name__ == "__main__" and "--worker" in sys.argv[1:]:
    raise SystemExit(_worker_main(sys.argv[1:]))
