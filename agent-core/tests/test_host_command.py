import sys
from tests.test_run_command import _load_run_command, temporary_agent_paths, ToolExecutor, ExecutorSession, ToolRegistry
from host_scope import add_host_root, load_host_scope, save_host_scope, set_host_root_execute


def test_host_command(tmp_path, monkeypatch):
    with temporary_agent_paths(copy_tool_dirs=("common/run_command",)) as paths:
        mod = _load_run_command(paths.evolve / "tools/common/run_command/main.py")
        mod._agent_root = lambda: paths.agent_root
        config = load_host_scope(paths)
        add_host_root(paths, config, host_id="desktop", directory=tmp_path, label="test", write=True)
        save_host_scope(paths, config)
        folder = tmp_path / "测试"
        folder.mkdir()
        script = folder / "check.py"
        script.write_text('print("测试通过")', encoding="utf8")
        cmd = ("& " if sys.platform == "win32" else "") + f'"{sys.executable}" check.py'
        args = {"working_dir": "host:desktop/测试", "command": cmd}
        assert "未授权执行" in mod.run_command(args)["error"]
        set_host_root_execute(paths, config, "desktop", execute=True)
        save_host_scope(paths, config)
        for uri in ("host:unknown", "host:desktop/../escape", "host:desktop/测试/check.py", "host:unrestricted/AAAA"):
            assert not mod.run_command(dict(args, working_dir=uri))["ok"]
        assert not mod.run_command(dict(args, background=True))["ok"]
        assert mod.run_command(dict(args, dry_run=True))["cwd"] == args["working_dir"]
        result = mod.run_command({"cwd": args["working_dir"], "command": cmd})
        assert result["ok"] and "测试通过" in result["stdout"], result
        cards = []
        executor = ToolExecutor(registry=ToolRegistry.load(paths), session=ExecutorSession(allowed_evolved={"run_command"}), confirm_fn=lambda preview, allow_all: cards.append(preview) or "y")
        run = executor.run("run_evolved", {"tool_name":"run_command", "arguments":args})
        assert run.ok, run
        assert len(cards) == 1 and args["working_dir"] in str(cards)
        import approval_preferences
        monkeypatch.setattr(approval_preferences, "load_approval_preferences", lambda paths: "unrestricted")
        run = executor.run("run_evolved", {"tool_name":"run_command", "arguments":args})
        assert run.ok and len(cards) == 1, run
        script.write_text('raise SystemExit(7)', encoding="utf8")
        failure = mod.run_command(args)
        assert not failure["ok"] and failure["exit_code"] == 7, failure
        set_host_root_execute(paths, config, "desktop", execute=False)
        save_host_scope(paths, config)
        assert "未授权执行" in mod.run_command(args)["error"]
        blocked = executor.run("run_evolved", {"tool_name":"run_command", "arguments":args})
        assert not blocked.ok and "未授权执行" in str(blocked), blocked
