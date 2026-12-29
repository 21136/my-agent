from __future__ import annotations

import sys
from pathlib import Path

import pytest

AGENT_CORE = Path(__file__).resolve().parents[1]
if str(AGENT_CORE) not in sys.path:
    sys.path.insert(0, str(AGENT_CORE))

from host_scope import add_host_root, empty_host_scope, save_host_scope
from tests.isolation_helpers import temporary_agent_paths
from tools.builtin.verify_local_web import (
    _read_static_resource,
    _resolve_static_entry,
    run,
)


def _write_page(root: Path) -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / "index.html").write_text(
        """<!doctype html><html><head><title>Static fixture</title><link rel="stylesheet" href="/site.css"></head>
<body><h1 id="headline">before</h1><button id="go">Update</button><script src="/app.js"></script>
<img src="/nested/escape.png"><img src="http://example.invalid/pixel.png"></body></html>""",
        encoding="utf-8",
    )
    (root / "site.css").write_text("body { background: rgb(18, 24, 32); }", encoding="utf-8")
    (root / "app.js").write_text(
        "document.querySelector('#go').addEventListener('click', () => document.querySelector('#headline').textContent='after');",
        encoding="utf-8",
    )
    (root / "outside.png").write_bytes(b"not-served")


def test_path_source_is_workspace_project_scoped_and_url_is_exclusive():
    with temporary_agent_paths() as paths:
        project = paths.workspace / "demo"
        _write_page(project)
        entry, root, logical = _resolve_static_entry("workspace/demo/index.html", paths)
        assert entry == (project / "index.html").resolve()
        assert root == project.resolve()
        assert logical == "workspace/demo/index.html"
        for path in (
            "demo/index.html", "workspace/index.html", "workspace/../demo/index.html",
            "workspace/demo/../secret/index.html", "workspace/demo/.env/index.html",
            "workspace/demo/readme.md", "C:/outside/index.html",
        ):
            with pytest.raises(ValueError):
                _resolve_static_entry(path, paths)
        missing = run({"path": "workspace/demo/index.html", "url": "http://127.0.0.1:5173/"}, paths=paths)
        assert not missing.ok and missing.error.code == "validation_error"
        neither = run({"screenshot": False}, paths=paths)
        assert not neither.ok and neither.error.code == "validation_error"


def test_host_source_reuses_read_authority_and_blocks_sensitive_or_linked_paths(tmp_path):
    with temporary_agent_paths() as paths:
        host = tmp_path / "DesktopRoot"
        _write_page(host / "site")
        config = empty_host_scope()
        add_host_root(paths, config, host_id="desktop", directory=host, label="Desktop", read=True)
        save_host_scope(paths, config)
        entry, _root, logical = _resolve_static_entry("host:desktop/site/index.html", paths)
        assert entry == (host / "site" / "index.html").resolve()
        assert logical == "host:desktop/site/index.html"
        session_dir = paths.data / "sessions" / "host-static-fixture"
        session_dir.mkdir(parents=True)
        result = run({"path": "host:desktop/site/index.html", "screenshot": False},
                     paths=paths, session_dir=session_dir)
        assert result.ok, result.error
        assert result.data["url"] == "http://127.0.0.1:5173/"
        assert "Static fixture" in result.data["title"]
        with pytest.raises(ValueError):
            _resolve_static_entry("host:missing/site/index.html", paths)
        private = host / ".ssh"
        private.mkdir()
        (private / "index.html").write_text("private", encoding="utf-8")
        with pytest.raises(ValueError):
            _resolve_static_entry("host:desktop/.ssh/index.html", paths)
        outside = tmp_path / "outside.js"
        outside.write_text("secret", encoding="utf-8")
        link = host / "site" / "escape.js"
        try:
            link.symlink_to(outside)
        except (OSError, NotImplementedError):
            pytest.skip("symlinks are unavailable in this environment")
        assert _read_static_resource((host / "site").resolve(), "http://127.0.0.1:5173/escape.js",
                                     (host / "site" / "index.html").resolve()) is None


def test_static_resources_cannot_escape_directory_or_virtual_origin():
    with temporary_agent_paths() as paths:
        root = paths.workspace / "demo"
        _write_page(root)
        entry = (root / "index.html").resolve()
        static_root = root.resolve()
        assert _read_static_resource(static_root, "http://127.0.0.1:5173/site.css", entry)[0].startswith(b"body")
        for url in (
            "http://example.invalid/site.css", "http://127.0.0.1:5174/site.css",
            "http://127.0.0.1:5173/%2e%2e/outside.png", "http://127.0.0.1:5173/nested/escape.png",
            "http://127.0.0.1:5173/.env", "http://127.0.0.1:5173/outside.exe",
        ):
            assert _read_static_resource(static_root, url, entry) is None


def test_real_playwright_static_page_uses_virtual_origin_without_serving_outside(tmp_path):
    with temporary_agent_paths() as paths:
        project = paths.workspace / "demo"
        _write_page(project)
        session_dir = paths.data / "sessions" / "static-fixture"
        session_dir.mkdir(parents=True)
        result = run({
            "path": "workspace/demo/index.html",
            "actions": [{"type": "click", "selector": "#go"}],
            "screenshot": True,
        }, paths=paths, session_dir=session_dir)
        assert result.ok, result.error
        assert result.data["url"] == "http://127.0.0.1:5173/"
        assert result.data["source_path"] == "workspace/demo/index.html"
        assert "after" in result.data["dom_html_excerpt"]
        assert any("nested/escape.png" in item for item in result.data["blocked_requests"])
        assert any("example.invalid" in item for item in result.data["blocked_requests"])
        assert result.data["screenshot_path"]
        screenshot = paths.resolve_under_agent(result.data["screenshot_path"], must_exist=True)
        assert screenshot.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
        assert result.data["screenshot_sha256"]
        assert result.data["screenshot_bytes"] == screenshot.stat().st_size
        assert result.data["display_paths"] == [result.data["screenshot_path"]]