from __future__ import annotations

import subprocess
import sys
import textwrap
from pathlib import Path


_CORE = Path(__file__).resolve().parents[1]


def _startup_probe(tmp_path, body, *, import_server=True):
    sandbox_core = tmp_path / ".worktrees" / "sandbox" / "agent-core"
    sandbox_core.mkdir(parents=True)
    for module in ("self_evolution_selected_sync_git", "self_evolution_selected_sync_verify",
                   "self_evolution_auto_runner", "self_evolution_operator_image"):
        (sandbox_core / f"{module}.py").write_text("SANDBOX_SHADOW = True\n", encoding="utf-8")
    shadow_package = sandbox_core / "self_evolution_support"
    shadow_package.mkdir()
    (shadow_package / "__init__.py").write_text("SANDBOX_PACKAGE_SHADOW = True\n", encoding="utf-8")
    (shadow_package / "self_evolution_guidance.py").write_text(
        "SANDBOX_SHADOW = True\n", encoding="utf-8"
    )
    code = """
import asyncio
import importlib
import sys
from pathlib import Path

core, shadow = map(Path, sys.argv[1:])
sys.path.insert(0, str(core))

class ReachedRuntime(Exception):
    pass
""" + ("import server\n" if import_server else "") + textwrap.dedent(body)
    result = subprocess.run(
        [sys.executable, "-I", "-B", "-c", code, str(_CORE), str(sandbox_core)],
        cwd=tmp_path, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout


def test_dedicated_script_pins_before_eager_application_imports(tmp_path):
    _startup_probe(tmp_path, """
        import runpy

        sys.path.insert(0, str(shadow))
        script = core / "server.py"
        sys.argv = [str(script), "--self-evolution-auto-stable-launcher", "--help"]
        try:
            runpy.run_path(str(script), run_name="__main__")
        except SystemExit as exc:
            assert exc.code == 0
        else:
            raise AssertionError("the script did not reach argument parsing")
        runner = sys.modules["self_evolution_auto_runner"]
        assert Path(runner.__file__).resolve() == core / "self_evolution_auto_runner.py"
    """, import_server=False)


def test_dedicated_startup_pins_lazy_controls_when_sandbox_moves_to_front(tmp_path):
    _startup_probe(tmp_path, """
        original_finders = list(sys.meta_path)
        names = ("self_evolution_selected_sync_git", "self_evolution_selected_sync_verify",
                 "self_evolution_auto_runner", "self_evolution_operator_image",
                 "self_evolution_support", "self_evolution_support.self_evolution_guidance")
        assert "self_evolution_selected_sync_verify" not in sys.modules

        def discover():
            sys.path.insert(0, str(shadow))
            for name in names:
                module = importlib.import_module(name)
                if name == "self_evolution_support":
                    expected = core / "self_evolution_support" / "__init__.py"
                elif name.startswith("self_evolution_support."):
                    expected = core / "self_evolution_support" / (name.rsplit(".", 1)[-1] + ".py")
                else:
                    expected = core / (name + ".py")
                assert Path(module.__file__).resolve() == expected, module.__file__
            assert not sys.modules["self_evolution_support"].__dict__.get("SANDBOX_PACKAGE_SHADOW")
            assert sys.path[0] == str(shadow)
            raise ReachedRuntime

        server.AgentPaths.discover = staticmethod(discover)
        try:
            asyncio.run(server.run_server("127.0.0.1", 0, self_evolution_auto_stable_launcher=True,
                                          self_evolution_auto_policy_path="fixture-policy"))
        except ReachedRuntime:
            pass
        else:
            raise AssertionError("dedicated startup never reached runtime initialization")
        assert sys.meta_path == original_finders
    """)


def test_dedicated_startup_rejects_preexisting_wrong_origin_before_runtime(tmp_path):
    stdout = _startup_probe(tmp_path, """
        name = "self_evolution_selected_sync_verify"
        sys.path.insert(0, str(shadow))
        wrong = importlib.import_module(name)
        assert wrong.SANDBOX_SHADOW
        sys.path.pop(0)

        def discover():
            raise AssertionError("runtime must not initialize after a control import was shadowed")

        server.AgentPaths.discover = staticmethod(discover)
        original_finders = list(sys.meta_path)
        assert asyncio.run(server.run_server("127.0.0.1", 0, self_evolution_auto_stable_launcher=True,
                                             self_evolution_auto_policy_path="fixture-policy")) == 4
        assert sys.modules[name] is wrong
        assert sys.meta_path == original_finders
    """)
    assert '"error": "self_evolution_auto_source_rejected"' in stdout
    assert str(tmp_path) not in stdout


def test_dedicated_startup_rejects_preexisting_shadow_package_init(tmp_path):
    stdout = _startup_probe(tmp_path, """
        sys.path.insert(0, str(shadow))
        wrong = importlib.import_module("self_evolution_support")
        assert wrong.SANDBOX_PACKAGE_SHADOW
        sys.path.pop(0)

        def discover():
            raise AssertionError("runtime must not initialize after package init was shadowed")

        server.AgentPaths.discover = staticmethod(discover)
        original_finders = list(sys.meta_path)
        assert asyncio.run(server.run_server("127.0.0.1", 0, self_evolution_auto_stable_launcher=True,
                                             self_evolution_auto_policy_path="fixture-policy")) == 4
        assert sys.modules["self_evolution_support"] is wrong
        assert sys.meta_path == original_finders
    """)
    assert '"error": "self_evolution_auto_source_rejected"' in stdout
    assert str(tmp_path) not in stdout


def test_ordinary_sidecar_does_not_pin_or_preload_control_modules(tmp_path):
    _startup_probe(tmp_path, """
        original_finders = list(sys.meta_path)
        name = "self_evolution_selected_sync_verify"
        assert name not in sys.modules

        def discover():
            assert name not in sys.modules
            assert sys.meta_path == original_finders
            sys.path.insert(0, str(shadow))
            assert importlib.import_module(name).SANDBOX_SHADOW
            raise ReachedRuntime

        server.AgentPaths.discover = staticmethod(discover)
        try:
            asyncio.run(server.run_server("127.0.0.1", 0))
        except ReachedRuntime:
            pass
        else:
            raise AssertionError("ordinary startup never reached runtime initialization")
    """)


def test_self_evolution_support_package_init_is_protected():
    from self_evolution_protection import decision_for_model_write

    decision = decision_for_model_write("self_evolution_support/__init__.py")
    assert not decision.allowed
    assert decision.category == "self-evolution package initialization"
