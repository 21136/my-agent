"""move_to_trash — move workspace paths into a trash folder (P1 common)."""

from __future__ import annotations

import json
import os
import shutil
import stat
import sys
from pathlib import Path
from typing import Any

_DEFAULT_TRASH = "_trash"


def _agent_root() -> Path:
    current = Path(__file__).resolve().parent
    for directory in (current, *current.parents):
        evolve_marker = directory / "evolve"
        if (evolve_marker / "_index.core.toml").is_file() or (evolve_marker / "_index.toml").is_file():
            return directory
    raise RuntimeError("could not locate agent root")


def _agent_core_dir() -> Path:
    return _agent_root() / "agent-core"


def _load_paths():
    core = _agent_core_dir()
    if str(core) not in sys.path:
        sys.path.insert(0, str(core))
    from paths import AgentPaths, PathDeniedForWriteError, PathOutOfBoundsError

    return AgentPaths, PathDeniedForWriteError, PathOutOfBoundsError


def _renamed_target(target: Path) -> Path:
    parent = target.parent
    stem = target.stem if target.suffix else target.name
    suffix = target.suffix
    index = 1
    while True:
        candidate = parent / f"{stem}-{index}{suffix}"
        if not candidate.exists():
            return candidate
        index += 1


def _trash_destination(trash_root: Path, source: Path) -> Path:
    """Place under trash_root preserving basename; rename on conflict."""
    candidate = trash_root / source.name
    if not candidate.exists():
        return candidate
    return _renamed_target(candidate)


_HOST_TRASH = ".my-agent-trash"


def _reject_link_components(root: Path, relative: str) -> None:
    """Reject symlink/junction components, including a dangling final component."""
    current = root
    for part in Path(relative).parts:
        if part in ("", "."):
            continue
        current = current / part
        try:
            info = current.lstat()
        except FileNotFoundError:
            return
        if stat.S_ISLNK(info.st_mode) or (
            getattr(info, "st_file_attributes", 0)
            & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
        ):
            raise ValueError(f"host path contains a symlink or junction: {current}")


def _host_destination(trash_root: Path, source: Path) -> Path:
    candidate = trash_root / source.name
    if not os.path.lexists(candidate):
        return candidate
    stem = candidate.stem if candidate.suffix else candidate.name
    suffix = candidate.suffix
    index = 1
    while True:
        candidate = trash_root / f"{stem}-{index}{suffix}"
        if not os.path.lexists(candidate):
            return candidate
        index += 1


def _run_host_trash(paths: Any, payload: dict[str, Any], path_arg: str) -> dict[str, Any]:
    from host_scope import (
        HostPathDeniedError, HostRootNotFoundError, HostScopeConfigError,
        HostScopePermissionError, load_host_scope, parse_host_uri, resolve_host_path,
    )
    from paths import PathOutOfBoundsError

    if "trash_dir" in payload and payload["trash_dir"] != _DEFAULT_TRASH:
        return {"ok": False, "code": "validation_error", "error":
                "trash_dir is not supported for host paths; host root .my-agent-trash is used"}
    dry = payload.get("dry_run", False)
    if not isinstance(dry, bool):
        return {"ok": False, "code": "validation_error", "error": "dry_run must be a boolean"}
    try:
        config = load_host_scope(paths)
        host_id, rel = parse_host_uri(path_arg)
        # Authorization is checked before any filesystem mutation.
        source_info = resolve_host_path(path_arg, config=config, write=True, must_exist=True)
        if os.name != "nt":
            return {"ok": False, "code": "unsupported_platform", "error":
                    "host recoverable move is currently supported only on Windows"}
        root = source_info.host_root
        if rel == ".":
            raise ValueError("cannot trash the host root or an ancestor of the trash directory")
        _reject_link_components(root, rel)
        _reject_link_components(root, _HOST_TRASH)
        trash_uri = f"host:{host_id}/{_HOST_TRASH}"
        trash_root = resolve_host_path(trash_uri, config=config, write=True).absolute
        source = source_info.absolute
        if source == trash_root or source in trash_root.parents or trash_root in source.parents:
            raise ValueError("cannot trash the trash directory, its contents, or its ancestor")
        if trash_root.exists() and not trash_root.is_dir():
            raise ValueError("host trash path is not a directory")
        target = _host_destination(trash_root, source)
        target_rel = target.relative_to(root).as_posix()
        resolve_host_path(f"host:{host_id}/{target_rel}", config=config, write=True)
        preview = {"ok": True, "path": f"host:{host_id}/{source_info.relative}",
                   "trash_path": f"host:{host_id}/{target_rel}",
                   "disposal": "controlled_recoverable_move", "skipped": False,
                   "description": "my-agent recoverable staging; not the Windows Recycle Bin"}
        if dry:
            preview["dry_run"] = True
            return preview
        trash_root.mkdir(exist_ok=True)
        # Recheck links, source policy and trash policy after directory creation and
        # immediately before rename. os.rename on Windows refuses existing targets.
        config = load_host_scope(paths)
        _reject_link_components(root, rel)
        _reject_link_components(root, _HOST_TRASH)
        current = resolve_host_path(path_arg, config=config, write=True, must_exist=True)
        current_trash = resolve_host_path(trash_uri, config=config, write=True, must_exist=True)
        current_target = resolve_host_path(f"host:{host_id}/{target_rel}", config=config, write=True)
        if (
            current.absolute != source
            or current.host_root != root
            or current_trash.absolute != trash_root
            or current_target.absolute != target
        ):
            raise ValueError("host path or root changed during operation")
        os.rename(source, target)
        return preview
    except HostScopePermissionError as exc:
        return {"ok": False, "code": "host_scope_permission_denied", "error": str(exc)}
    except HostPathDeniedError as exc:
        return {"ok": False, "code": "host_scope_path_denied", "error": str(exc)}
    except HostRootNotFoundError as exc:
        return {"ok": False, "code": "host_root_not_found", "error": str(exc)}
    except PathOutOfBoundsError as exc:
        return {"ok": False, "code": "path_out_of_bounds", "error": str(exc)}
    except (ValueError, TypeError, HostScopeConfigError) as exc:
        return {"ok": False, "code": "validation_error", "error": str(exc)}
    except OSError as exc:
        return {"ok": False, "code": "filesystem_error", "error": str(exc)}


def run_trash(payload: dict[str, Any]) -> dict[str, Any]:
    """Stage agent-root paths or authorized host paths for later recovery."""
    AgentPaths, PathDeniedForWriteError, PathOutOfBoundsError = _load_paths()
    paths = AgentPaths.discover(start=_agent_root())

    path_arg = payload.get("path")
    if not isinstance(path_arg, str) or not path_arg.strip():
        return {"ok": False, "error": "path is required"}

    if path_arg.strip().lower().startswith("host:"):
        return _run_host_trash(paths, payload, path_arg.strip())

    trash_dir_arg = payload.get("trash_dir", _DEFAULT_TRASH)
    if not isinstance(trash_dir_arg, str) or not trash_dir_arg.strip():
        return {"ok": False, "error": "trash_dir must be a non-empty string"}

    dry_run = bool(payload.get("dry_run", False))

    try:
        source = paths.resolve_under_agent(path_arg, must_exist=True)
        trash_root = paths.resolve_under_agent_for_write(trash_dir_arg, must_exist=False)
    except (PathOutOfBoundsError, PathDeniedForWriteError) as exc:
        return {"ok": False, "error": str(exc)}
    except (TypeError, ValueError, FileNotFoundError) as exc:
        return {"ok": False, "error": str(exc)}

    rel_source = paths.to_agent_relative(source)

    if source.resolve() == trash_root.resolve():
        return {"ok": False, "error": "cannot trash the trash directory itself"}

    try:
        source.resolve().relative_to(trash_root.resolve())
        return {"ok": False, "error": "path is already under trash_dir"}
    except ValueError:
        pass

    target = _trash_destination(trash_root, source)
    rel_trash = paths.to_agent_relative(target)

    if dry_run:
        return {
            "ok": True,
            "dry_run": True,
            "path": rel_source,
            "trash_path": rel_trash,
            "skipped": False,
        }

    try:
        trash_root.mkdir(parents=True, exist_ok=True)
        shutil.move(str(source), str(target))
    except OSError as exc:
        return {"ok": False, "error": str(exc)}

    return {
        "ok": True,
        "path": rel_source,
        "trash_path": rel_trash,
        "skipped": False,
    }


def main() -> None:
    core = _agent_core_dir()
    if str(core) not in sys.path:
        sys.path.insert(0, str(core))
    from evolve_tool_io import run_tool_main
    run_tool_main(run_trash)


def _demo() -> None:
    core = _agent_core_dir()
    if str(core) not in sys.path:
        sys.path.insert(0, str(core))

    from paths import AgentPaths
    from tools.builtin.run_evolved import run
    from tools.registry import ToolRegistry

    paths = AgentPaths.discover()
    registry = ToolRegistry.load(paths)
    tool = registry.get_evolved("move_to_trash")
    assert tool is not None and tool.status == "active"
    print("[PASS] registry loads move_to_trash (active)")

    rel = "workspace/_trash_demo.txt"
    source = paths.agent_root / rel
    source.write_text("delete me", encoding="utf-8")
    trash_file = paths.agent_root / "_trash/_trash_demo.txt"

    dry = run(
        {
            "tool_name": "move_to_trash",
            "arguments": {"path": rel},
            "dry_run": True,
        },
        registry=registry,
    )
    assert dry.ok and source.is_file()
    print("[PASS] dry_run does not move")

    live = run(
        {
            "tool_name": "move_to_trash",
            "arguments": {"path": rel},
            "dry_run": False,
        },
        registry=registry,
    )
    assert live.ok and not source.exists() and trash_file.is_file()
    assert trash_file.read_text(encoding="utf-8") == "delete me"
    print("[PASS] live move to _trash")

    trash_file.unlink()
    # remove test directories only; real _trash/ may have other content
    trash_demo_dir = paths.agent_root / "_trash/_trash_demo_dir"
    if trash_demo_dir.is_dir():
        shutil.rmtree(trash_demo_dir)

    nested = paths.agent_root / "workspace/_trash_demo_dir"
    nested.mkdir(exist_ok=True)
    (nested / "a.txt").write_text("a", encoding="utf-8")

    dir_live = run(
        {
            "tool_name": "move_to_trash",
            "arguments": {"path": "workspace/_trash_demo_dir"},
            "dry_run": False,
        },
        registry=registry,
    )
    assert dir_live.ok and not nested.exists()
    assert (paths.agent_root / "_trash/_trash_demo_dir/a.txt").is_file()
    print("[PASS] directory moved to trash")

    shutil.rmtree(paths.agent_root / "_trash/_trash_demo_dir")

    bad = run(
        {
            "tool_name": "move_to_trash",
            "arguments": {"path": "../outside.txt"},
            "dry_run": False,
        },
        registry=registry,
    )
    assert not bad.ok
    print("[PASS] path_out_of_bounds rejected")


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "demo":
        _demo()
    else:
        main()
