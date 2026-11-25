from __future__ import annotations

import sys
from pathlib import Path

import pytest

_AGENT_CORE = Path(__file__).resolve().parents[1]
if str(_AGENT_CORE) not in sys.path:
    sys.path.insert(0, str(_AGENT_CORE))

from host_scope import add_host_root, empty_host_scope, save_host_scope
from paths import AgentPaths
from tools.builtin import download_image
from tools.executor import ExecutorSession, ToolExecutor
from tools.registry import ToolRegistry

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + b"\x00" * 12


@pytest.fixture
def host_paths(tmp_path: Path) -> tuple[AgentPaths, Path]:
    root = tmp_path / "agent"
    (root / "evolve" / "_index.toml").parent.mkdir(parents=True)
    (root / "evolve" / "_index.toml").write_text("", encoding="utf-8")
    paths = AgentPaths.from_root(root)
    host = tmp_path / "Desktop"
    host.mkdir()
    config = empty_host_scope()
    add_host_root(paths, config, host_id="desktop", directory=host, label="Desktop", read=True, write=True)
    save_host_scope(paths, config)
    import shutil
    source = Path(__file__).resolve().parents[2] / "evolve" / "tools" / "common" / "download_image"
    target = root / "evolve" / "tools" / "common" / "download_image"
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(source, target)
    core_source = Path(__file__).resolve().parents[1]
    core_target = root / "agent-core"
    (core_target / "tools" / "builtin").mkdir(parents=True, exist_ok=True)
    for rel in ("paths.py", "host_scope.py", "tools/__init__.py", "tools/schema.py", "tools/builtin/__init__.py", "tools/builtin/download_image.py"):
        destination = core_target / rel
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(core_source / rel, destination)
    return paths, host


def test_discovery_extracts_and_deduplicates_public_image_candidates(monkeypatch, host_paths):
    paths, _host = host_paths
    monkeypatch.setattr(download_image, "_resolve_public", lambda _url: ("example.test", 443, "8.8.8.8"))
    monkeypatch.setattr(
        download_image,
        "_request_public",
        lambda url, **_kwargs: ("https://gallery.example/album", {"content-type": "text/html; charset=utf-8"},
                                b'<meta property="og:image" content="/cover.jpg"><img src="/cover.jpg" srcset="/small.jpg 1x, /large.webp 2x">'),
    )
    result = download_image.run(
        {"action": "discover_candidates", "page_url": "https://gallery.example/album"}, paths=paths,
    )
    assert result.ok
    assert [item["url"] for item in result.data["candidates"]] == [
        "https://gallery.example/cover.jpg",
        "https://gallery.example/small.jpg",
        "https://gallery.example/large.webp",
    ]


def test_download_saves_valid_image_atomically_and_returns_digest(monkeypatch, host_paths):
    paths, host = host_paths
    monkeypatch.setattr(download_image, "_resolve_public", lambda _url: ("example.test", 443, "8.8.8.8"))
    monkeypatch.setattr(
        download_image,
        "_request_public",
        lambda url, **_kwargs: (url, {"content-type": "image/png"}, PNG),
    )
    result = download_image.run(
        {"action": "download", "url": "https://cdn.example/a.png", "destination": "host:desktop/new/shot.png"},
        paths=paths,
    )
    target = host / "new" / "shot.png"
    assert result.ok
    assert target.read_bytes() == PNG
    assert result.data["destination"] == "host:desktop/new/shot.png"
    assert result.data["sha256"] == "25f927dc49e3d310b53d21ee94a3ce0df5218d8bce56804cb4a0050cb76db86e"  # fixture digest


def test_existing_target_is_never_overwritten(monkeypatch, host_paths):
    paths, host = host_paths
    monkeypatch.setattr(download_image, "_resolve_public", lambda _url: ("example.test", 443, "8.8.8.8"))
    target = host / "existing.png"
    target.write_bytes(b"user data")
    monkeypatch.setattr(download_image, "_request_public", lambda *_a, **_k: ("https://cdn.example/a.png", {"content-type": "image/png"}, PNG))
    result = download_image.run(
        {"action": "download", "url": "https://cdn.example/a.png", "destination": "host:desktop/existing.png"}, paths=paths,
    )
    assert not result.ok
    assert target.read_bytes() == b"user data"


def test_symlinked_destination_parent_is_rejected_without_writing(monkeypatch, host_paths, tmp_path):
    paths, host = host_paths
    monkeypatch.setattr(download_image, "_resolve_public", lambda _url: ("example.test", 443, "8.8.8.8"))
    outside = tmp_path / "outside"
    outside.mkdir()
    try:
        (host / "linked").symlink_to(outside, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"symlink creation unavailable: {exc}")
    monkeypatch.setattr(download_image, "_request_public", lambda *_a, **_k: ("https://cdn.example/a.png", {"content-type": "image/png"}, PNG))
    result = download_image.run(
        {"action": "download", "url": "https://cdn.example/a.png", "destination": "host:desktop/linked/escape.png"}, paths=paths,
    )
    assert not result.ok
    assert not (outside / "escape.png").exists()


def test_executor_rechecks_host_scope_after_confirmation(monkeypatch, host_paths):
    paths, host = host_paths
    monkeypatch.setattr(download_image, "_resolve_public", lambda _url: ("example.test", 443, "8.8.8.8"))
    registry = ToolRegistry.load(paths)
    assert registry.get_evolved("download_image") is not None
    def revoke_scope(_preview: str, allow_all: bool) -> str:
        assert allow_all is False
        config_path = paths.data / "host_scope.json"
        payload = __import__("json").loads(config_path.read_text(encoding="utf-8"))
        payload["host_roots"][0]["write"] = False
        config_path.write_text(__import__("json").dumps(payload), encoding="utf-8")
        return "y"
    executor = ToolExecutor(registry=registry, session=ExecutorSession(), confirm_fn=revoke_scope)
    result = executor.run("run_evolved", {
        "tool_name": "download_image",
        "arguments": {"action": "download", "url": "https://cdn.example/a.png", "destination": "host:desktop/new/shot.png"},
    })
    assert not result.ok
    assert result.error.code == "host_confirmation_stale"
    assert not (host / "new" / "shot.png").exists()


def test_executor_requires_visible_confirmation_with_host_absolute_target(host_paths):
    paths, host = host_paths
    registry = ToolRegistry.load(paths)
    previews: list[str] = []
    executor = ToolExecutor(registry=registry, session=ExecutorSession(), confirm_fn=lambda preview, allow: previews.append(preview) or "n")
    result = executor.run("run_evolved", {
        "tool_name": "download_image",
        "arguments": {"action": "download", "url": "https://cdn.example/a.png", "destination": "host:desktop/new/shot.png"},
    })
    assert not result.ok and result.error.code == "confirm_rejected"
    assert previews and str(host / "new" / "shot.png") in previews[0]




def test_request_uses_the_validated_ip_without_a_second_dns_lookup(monkeypatch):
    calls = []
    class Response:
        status = 200
        def getheaders(self):
            return [("Content-Type", "image/png")]
        def read(self, amount):
            if not hasattr(self, "done"):
                self.done = True
                return PNG
            return b""
    class Connection:
        def __init__(self, host, port, address, timeout):
            calls.append((host, port, address))
        def request(self, *_args, **_kwargs):
            pass
        def getresponse(self):
            return Response()
        def close(self):
            pass
    dns_calls = []
    monkeypatch.setattr(download_image.socket, "getaddrinfo", lambda *a, **k: dns_calls.append(a) or [(None, None, None, None, ("8.8.8.8", 0))])
    monkeypatch.setattr(download_image, "_PinnedHTTPSConnection", Connection)
    _final, _headers, body = download_image._request_public("https://cdn.example/a.png", max_bytes=1024)
    assert body == PNG
    assert calls == [("cdn.example", 443, "8.8.8.8")]
    assert len(dns_calls) == 1


def test_private_dns_answer_is_rejected(monkeypatch):
    monkeypatch.setattr(download_image.socket, "getaddrinfo", lambda *_a, **_k: [(None, None, None, None, ("127.0.0.1", 0))])
    with pytest.raises(download_image.DownloadImageError, match="non-public"):
        download_image._resolve_public("https://cdn.example/a.png")


def test_mime_or_signature_mismatch_is_rejected():
    with pytest.raises(download_image.DownloadImageError, match="Content-Type"):
        download_image._identify_image(PNG, "image/jpeg")
    with pytest.raises(download_image.DownloadImageError, match="supported raster"):
        download_image._identify_image(b"<html>not image</html>", "image/png")


def test_concurrent_downloads_never_overwrite_and_publish_only_one_file(monkeypatch, host_paths):
    import threading
    from concurrent.futures import ThreadPoolExecutor
    paths, host = host_paths
    monkeypatch.setattr(download_image, "_resolve_public", lambda _url: ("example.test", 443, "8.8.8.8"))
    barrier = threading.Barrier(2)
    def response(url, **_kwargs):
        barrier.wait(timeout=5)
        return url, {"content-type": "image/png"}, PNG
    monkeypatch.setattr(download_image, "_request_public", response)
    args = {"action": "download", "url": "https://cdn.example/a.png", "destination": "host:desktop/new/shot.png"}
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _n: download_image.run(args, paths=paths), range(2)))
    assert sum(result.ok for result in results) == 1
    assert (host / "new" / "shot.png").read_bytes() == PNG
    assert list((host / "new").glob(".download-image-*.part")) == []


def test_atomic_publish_unsupported_filesystem_fails_closed(monkeypatch, host_paths):
    paths, host = host_paths
    monkeypatch.setattr(download_image, "_resolve_public", lambda _url: ("example.test", 443, "8.8.8.8"))
    monkeypatch.setattr(download_image, "_request_public", lambda url, **_kwargs: (url, {"content-type": "image/png"}, PNG))
    monkeypatch.setattr(download_image.os, "link", lambda *_a: (_ for _ in ()).throw(OSError("unsupported")))
    result = download_image.run({"action": "download", "url": "https://cdn.example/a.png", "destination": "host:desktop/new/shot.png"}, paths=paths)
    assert not result.ok and result.error.code == "atomic_publish_failed"
    assert not (host / "new" / "shot.png").exists()
    assert list((host / "new").glob(".download-image-*.part")) == []


def test_streamed_body_over_limit_is_rejected(monkeypatch):
    class Response:
        status = 200
        def getheaders(self): return [("Content-Type", "image/png")]
        def read(self, amount):
            if not hasattr(self, "done"):
                self.done = True
                return b"x" * min(amount, 9)
            return b""
    class Connection:
        def __init__(self, *_a): pass
        def request(self, *_a, **_k): pass
        def getresponse(self): return Response()
        def close(self): pass
    monkeypatch.setattr(download_image, "_resolve_public", lambda _url: ("cdn.example", 443, "8.8.8.8"))
    monkeypatch.setattr(download_image, "_PinnedHTTPSConnection", Connection)
    with pytest.raises(download_image.DownloadImageError) as error:
        download_image._request_public("https://cdn.example/a.png", max_bytes=8)
    assert error.value.code == "too_large"


def test_redirect_target_is_publicly_resolved_before_connect(monkeypatch):
    requests = []
    class Response:
        def __init__(self, status, headers): self.status, self._headers = status, headers
        def getheaders(self): return list(self._headers.items())
        def read(self, _amount): return b""
    class Connection:
        def __init__(self, host, port, address, timeout): requests.append((host, address))
        def request(self, *_a, **_k): pass
        def getresponse(self): return Response(302, {"Location": "http://127.0.0.1/private"})
        def close(self): pass
    monkeypatch.setattr(download_image.socket, "getaddrinfo", lambda *_a, **_k: [(None, None, None, None, ("8.8.8.8", 443))])
    monkeypatch.setattr(download_image, "_PinnedHTTPSConnection", Connection)
    with pytest.raises(download_image.DownloadImageError) as error:
        download_image._request_public("https://cdn.example/a.png", max_bytes=1024)
    assert error.value.code == "blocked_host"
    assert requests == [("cdn.example", "8.8.8.8")]


def test_new_subdirectories_are_created_and_identity_remains_bound(monkeypatch, host_paths):
    paths, host = host_paths
    monkeypatch.setattr(download_image, "_resolve_public", lambda _url: ("example.test", 443, "8.8.8.8"))
    monkeypatch.setattr(download_image, "_request_public", lambda url, **_kwargs: (url, {"content-type": "image/png"}, PNG))
    result = download_image.run({"action": "download", "url": "https://cdn.example/a.png", "destination": "host:desktop/nested/new/shot.png"}, paths=paths)
    assert result.ok
    assert (host / "nested" / "new" / "shot.png").read_bytes() == PNG
    assert not list(host.rglob(".download-image-*.part"))


def test_host_revoked_after_network_fetch_is_rechecked_before_write(monkeypatch, host_paths):
    paths, host = host_paths
    def revoke_then_return(url, **_kwargs):
        import json
        config_path = paths.data / "host_scope.json"
        payload = json.loads(config_path.read_text(encoding="utf-8"))
        payload["host_roots"][0]["write"] = False
        config_path.write_text(json.dumps(payload), encoding="utf-8")
        return url, {"content-type": "image/png"}, PNG
    monkeypatch.setattr(download_image, "_resolve_public", lambda _url: ("example.test", 443, "8.8.8.8"))
    monkeypatch.setattr(download_image, "_request_public", revoke_then_return)
    result = download_image.run({"action": "download", "url": "https://cdn.example/a.png", "destination": "host:desktop/new/shot.png"}, paths=paths)
    assert not result.ok
    assert result.error.code == "host_confirmation_stale"
    assert not (host / "new" / "shot.png").exists()

def test_evolved_subprocess_entrypoint_returns_tool_result():
    from tools.builtin.run_evolved import execute_evolved_tool
    root = Path(__file__).resolve().parents[2]
    paths = AgentPaths.from_root(root)
    tool = ToolRegistry.load(paths).get_evolved("download_image")
    assert tool is not None
    response = execute_evolved_tool(tool, {"action": "invalid"}, dry_run=False, dry_run_explicit=False)
    assert response["ok"] is False
    assert response["error"]["code"] == "validation_error"
    assert "action" in response["error"]["message"]

def test_executor_dispatches_download_image_through_registered_tool(host_paths):
    paths, _host = host_paths
    registry = ToolRegistry.load(paths)
    executor = ToolExecutor(registry=registry, session=ExecutorSession(), confirm_fn=lambda _preview, allow: "y" if not allow else pytest.fail("must not offer approve-all"))
    result = executor.run("run_evolved", {"tool_name": "download_image", "arguments": {"action": "invalid"}})
    assert not result.ok
    assert result.error.code == "validation_error"
    assert "action" in result.error.message


@pytest.mark.parametrize("destination", ["host:desktop/../outside.png", "host:desktop/new/../../outside.png", "C:/outside.png"])
def test_path_traversal_and_absolute_destinations_are_rejected(monkeypatch, host_paths, destination):
    paths, host = host_paths
    monkeypatch.setattr(download_image, "_resolve_public", lambda _url: ("example.test", 443, "8.8.8.8"))
    monkeypatch.setattr(download_image, "_request_public", lambda url, **_kwargs: (url, {"content-type": "image/png"}, PNG))
    result = download_image.run({"action": "download", "url": "https://cdn.example/a.png", "destination": destination}, paths=paths)
    assert not result.ok
    assert not list(host.rglob("*.png"))

def test_download_rejects_scope_root_swap_after_executor_binding(monkeypatch, host_paths, tmp_path):
    import json
    from host_scope import add_host_root, empty_host_scope, save_host_scope
    paths, original_host = host_paths
    replacement_host = tmp_path / "ReplacementDesktop"
    replacement_host.mkdir()
    replacement_config = empty_host_scope()
    add_host_root(paths, replacement_config, host_id="desktop", directory=replacement_host, label="Desktop", read=True, write=True)
    binding = download_image.prepare_destination(paths, "host:desktop/new/shot.png").to_payload()
    save_host_scope(paths, replacement_config)
    monkeypatch.setattr(download_image, "_resolve_public", lambda _url: ("example.test", 443, "8.8.8.8"))
    monkeypatch.setattr(download_image, "_request_public", lambda *_a, **_k: pytest.fail("stale binding must be rejected before network access"))
    result = download_image.run(
        {"action": "download", "url": "https://cdn.example/a.png", "destination": "host:desktop/new/shot.png"},
        paths=paths,
        expected_binding=binding,
    )
    assert not result.ok
    assert result.error.code == "host_confirmation_stale"
    assert not list(original_host.rglob("*.png"))
    assert not list(replacement_host.rglob("*.png"))

def test_executor_binding_survives_scope_swap_between_post_confirm_check_and_subprocess(monkeypatch, host_paths, tmp_path):
    import json
    from host_scope import add_host_root, empty_host_scope, save_host_scope
    from tools.builtin import run_evolved as run_evolved_module
    paths, original_host = host_paths
    replacement_host = tmp_path / "ReplacementDesktop"
    replacement_host.mkdir()
    replacement_config = empty_host_scope()
    add_host_root(paths, replacement_config, host_id="desktop", directory=replacement_host, label="Desktop", read=True, write=True)
    registry = ToolRegistry.load(paths)
    executor = ToolExecutor(registry=registry, session=ExecutorSession(), confirm_fn=lambda _preview, allow: "y" if not allow else pytest.fail("approve-all must be disabled"))
    original_execute_builtin = executor._execute_builtin
    def swap_then_execute(name, arguments, **kwargs):
        assert kwargs.get("trusted_download_binding") is not None
        save_host_scope(paths, replacement_config)
        return original_execute_builtin(name, arguments, **kwargs)
    monkeypatch.setattr(executor, "_execute_builtin", swap_then_execute)
    monkeypatch.setattr(download_image, "_resolve_public", lambda _url: ("example.test", 443, "8.8.8.8"))
    monkeypatch.setattr(download_image, "_request_public", lambda *_a, **_k: pytest.fail("stale executor binding must stop before network"))
    result = executor.run("run_evolved", {"tool_name": "download_image", "arguments": {
        "action": "download", "url": "https://cdn.example/a.png", "destination": "host:desktop/new/shot.png",
    }})
    assert not result.ok
    assert result.error.code == "validation_error"
    assert result.error.details["error"]["code"] == "host_confirmation_stale"
    assert not list(original_host.rglob("*.png"))
    assert not list(replacement_host.rglob("*.png"))
