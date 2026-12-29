from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

CORE = Path(__file__).resolve().parents[1]
if str(CORE) not in sys.path:
    sys.path.insert(0, str(CORE))

from tests.test_run_command import _load_run_command, temporary_agent_paths
from host_scope import add_host_root, load_host_scope, save_host_scope, set_host_root_execute


@pytest.mark.skipif(sys.platform != "win32", reason="validates Windows PowerShell native stdin encoding")
def test_host_powershell_here_string_delivers_chinese_to_python_stdin(tmp_path):
    with temporary_agent_paths(copy_tool_dirs=("common/run_command",)) as paths:
        module = _load_run_command(paths.evolve / "tools" / "common" / "run_command" / "main.py")
        module._agent_root = lambda: paths.agent_root
        root = tmp_path / "desktop"
        game_dir = root / "斗地主"
        game_dir.mkdir(parents=True)
        config = load_host_scope(paths)
        add_host_root(paths, config, host_id="desktop", directory=root, label="local dev", write=True)
        set_host_root_execute(paths, config, "desktop", execute=True)
        save_host_scope(paths, config)

        command = "@'\nprint('斗地主：中文管道通过')\n'@ | python -"
        result = module.run_command({
            "command": command,
            "working_dir": "host:desktop/斗地主",
        })

        assert result["ok"], result
        assert result["stdout"].strip() == "斗地主：中文管道通过"
        assert result["cwd"] == "host:desktop/斗地主"


def test_runtime_summary_reports_windows_shell_python_and_local_project_dependencies(tmp_path, monkeypatch):
    import runtime_capabilities as capabilities

    desktop = tmp_path / "desktop"
    (desktop / "node_modules").mkdir(parents=True)
    session = SimpleNamespace(
        meta=SimpleNamespace(turn_mode="agent"),
        paths=SimpleNamespace(agent_root=tmp_path),
    )
    executor = SimpleNamespace(session=SimpleNamespace(
        ordinary_work_intent="execute", blocked_tools=(), allowed_evolved=(),
    ))
    available = {"pwsh", "python", "node", "npm", "git"}
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(capabilities.shutil, "which", lambda name: name if name in available else None)
    monkeypatch.setattr(capabilities.importlib.util, "find_spec", lambda name: object() if name in {"pytest", "playwright"} else None)
    monkeypatch.setitem(sys.modules, "host_scope", SimpleNamespace(load_host_scope=lambda _paths: SimpleNamespace(host_roots=[])))

    summary = capabilities.runtime_capability_summary(session, executor, [], [])

    assert "Windows/" in summary
    assert "PowerShell 7" in summary
    assert "Python,Node,npm,Git" in summary
    assert "Python包=pytest,playwright" in summary
    assert "Desktop的node_modules=存在" in summary
    assert "仅检测，未运行" in summary
