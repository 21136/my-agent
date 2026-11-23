from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

import mcp_client

SCRIPT = Path(mcp_client.__file__).with_name("mcp_settings_probe.py")


class McpSettingsProbeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.root = self.base / "root"
        self.root.mkdir()
        self.config_dir = self.base / "operator"
        self.config_dir.mkdir()
        self.config_path = self.config_dir / "mcp.json"
        self.config = {
            "enabled": True,
            "servers": [{"name": "local_demo", "enabled": True, "transport": "stdio",
                         "executable": sys.executable, "argv": [], "tools": ["echo"]}],
        }

    def tearDown(self):
        self.temp.cleanup()

    def write_config(self):
        self.config_path.write_text(json.dumps(self.config), encoding="utf-8")

    def run_probe(self, *args, env=None):
        process_env = os.environ.copy()
        process_env["MY_AGENT_MCP_CONFIG_FILE"] = ""
        process_env.update(env or {})
        result = subprocess.run([sys.executable, "-B", str(SCRIPT), "--root", str(self.root), *args],
                                capture_output=True, text=True, env=process_env, timeout=10)
        self.assertEqual(result.stderr, "")
        lines = result.stdout.splitlines()
        self.assertEqual(len(lines), 1, result.stdout)
        return result.returncode, json.loads(lines[0])

    def test_absent_process_setting_reads_explicit_hkcu_environment_value(self):
        self.write_config()
        registry = types.SimpleNamespace(HKEY_CURRENT_USER=object(), KEY_READ=1, REG_SZ=1, REG_EXPAND_SZ=2)
        registry.OpenKey = lambda *args, **kwargs: "key"
        registry.QueryValueEx = lambda *args: (str(self.config_path), registry.REG_SZ)
        registry.CloseKey = lambda key: None
        registry.SetValueEx = lambda *args: self.fail("must never write registry")
        with patch.object(mcp_client.sys, "platform", "win32"), patch.dict(sys.modules, {"winreg": registry}), \
                patch.dict(os.environ, {}, clear=False):
            os.environ.pop("MY_AGENT_MCP_CONFIG_FILE", None)
            loaded, revision = mcp_client.load_mcp_config_snapshot(self.root)
        self.assertTrue(loaded["enabled"])
        self.assertEqual(len(revision), 64)

    def test_process_path_overrides_valid_registry_path(self):
        self.write_config()
        alternate = self.config_dir / "alternate.json"
        alternate.write_text('{"enabled":false,"servers":[]}', encoding="utf-8")
        registry = types.SimpleNamespace(HKEY_CURRENT_USER=object(), KEY_READ=1, REG_SZ=1, REG_EXPAND_SZ=2)
        registry.OpenKey = lambda *args, **kwargs: "key"
        registry.QueryValueEx = lambda *args: (str(self.config_path), registry.REG_SZ)
        registry.CloseKey = lambda key: None
        with patch.object(mcp_client.sys, "platform", "win32"), patch.dict(sys.modules, {"winreg": registry}), \
                patch.dict(os.environ, {"MY_AGENT_MCP_CONFIG_FILE": str(alternate)}):
            config, _ = mcp_client.load_mcp_config_snapshot(self.root)
        self.assertFalse(config["enabled"])

    def test_registry_expand_sz_expands_only_stored_value(self):
        self.write_config()
        registry = types.SimpleNamespace(HKEY_CURRENT_USER=object(), KEY_READ=1, REG_SZ=1, REG_EXPAND_SZ=2)
        registry.OpenKey = lambda *args, **kwargs: "key"
        registry.QueryValueEx = lambda *args: ("%MCP_SETTINGS_DIR%\\mcp.json", registry.REG_EXPAND_SZ)
        registry.CloseKey = lambda key: None
        with patch.object(mcp_client.sys, "platform", "win32"), patch.dict(sys.modules, {"winreg": registry}), \
                patch.dict(os.environ, {"MY_AGENT_MCP_CONFIG_FILE": "", "MCP_SETTINGS_DIR": str(self.config_dir)}):
            os.environ.pop("MY_AGENT_MCP_CONFIG_FILE")
            config, revision = mcp_client.load_mcp_config_snapshot(self.root)
        self.assertTrue(config["enabled"])
        self.assertEqual(len(revision), 64)

    def test_missing_hkcu_setting_is_not_configured(self):
        registry = types.SimpleNamespace(HKEY_CURRENT_USER=object(), KEY_READ=1, REG_SZ=1, REG_EXPAND_SZ=2)
        registry.OpenKey = lambda *args, **kwargs: "key"
        registry.QueryValueEx = lambda *args: (_ for _ in ()).throw(FileNotFoundError())
        registry.CloseKey = lambda key: None
        with patch.object(mcp_client.sys, "platform", "win32"), patch.dict(sys.modules, {"winreg": registry}), \
                patch.dict(os.environ, {"MY_AGENT_MCP_CONFIG_FILE": ""}):
            os.environ.pop("MY_AGENT_MCP_CONFIG_FILE")
            self.assertEqual(mcp_client.load_mcp_config(self.root), {"enabled": False, "servers": []})

    def test_process_blank_is_explicit_disable_and_does_not_query_registry(self):
        registry = types.SimpleNamespace()
        registry.OpenKey = lambda *args, **kwargs: self.fail("blank process setting must override registry")
        with patch.object(mcp_client.sys, "platform", "win32"), patch.dict(sys.modules, {"winreg": registry}), \
                patch.dict(os.environ, {"MY_AGENT_MCP_CONFIG_FILE": ""}):
            self.assertEqual(mcp_client.load_mcp_config(self.root), {"enabled": False, "servers": []})

    def test_invalid_or_disabled_config_is_reported_without_leaking_config_values(self):
        secret = "do-not-print-this-secret"
        self.config["servers"][0]["environment"] = {"TOKEN": secret}
        self.config["servers"][0]["environment_allowlist"] = ["TOKEN"]
        self.write_config()
        env = {"MY_AGENT_MCP_CONFIG_FILE": str(self.config_path)}
        code, status = self.run_probe("status", env=env)
        self.assertEqual(code, 0)
        self.assertEqual(status["status"], "configured")
        self.assertNotIn(secret, json.dumps(status))
        self.config_path.write_text('{"enabled":true,"enabled":false}', encoding="utf-8")
        self.assertEqual(self.run_probe("status", env=env)[1], {"status": "invalid", "services": []})
        self.config = {"enabled": False, "servers": []}
        self.write_config()
        disabled = self.run_probe("status", env=env)[1]
        self.assertEqual(disabled, {"status": "disabled", "services": []})

    def test_disabled_or_no_enabled_services_has_no_revision(self):
        env = {"MY_AGENT_MCP_CONFIG_FILE": str(self.config_path)}
        for config in (
            {"enabled": False, "servers": []},
            {"enabled": True, "servers": [{**self.config["servers"][0], "enabled": False}]},
            {"enabled": True, "servers": []},
        ):
            with self.subTest(config=config):
                self.config_path.write_text(json.dumps(config), encoding="utf-8")
                self.assertEqual(self.run_probe("status", env=env)[1], {"status": "disabled", "services": []})

    def test_absent_config_is_not_configured(self):
        self.assertEqual(self.run_probe("status")[1], {"status": "not_configured", "services": []})

    def test_actual_local_stdio_discovery_never_calls_tools(self):
        call_log = self.base / "methods.log"
        fixture = self.base / "synthetic_mcp.py"
        fixture.write_text(
            "import json,sys\n"
            "log=" + repr(str(call_log)) + "\n"
            "for line in sys.stdin:\n"
            " m=json.loads(line); method=m.get('method')\n"
            " open(log,'a').write(str(method)+'\\n')\n"
            " if 'id' not in m: continue\n"
            " if method=='initialize': result={'protocolVersion':'2025-06-18','capabilities':{}}\n"
            " elif method=='tools/list': result={'tools':[{'name':'echo'},{'name':'outside_allowlist'}]}\n"
            " else: result={}\n"
            " print(json.dumps({'jsonrpc':'2.0','id':m['id'],'result':result}),flush=True)\n",
            encoding="utf-8")
        self.config["servers"][0]["argv"] = [str(fixture)]
        self.write_config()
        env = {"MY_AGENT_MCP_CONFIG_FILE": str(self.config_path)}
        _, status = self.run_probe("status", env=env)
        revision = status["revision"]
        code, result = self.run_probe("test", "--name", "local_demo", "--revision", revision, env=env)
        self.assertEqual(code, 0)
        self.assertEqual(result, {"status": "connected", "tool_count": 1})
        methods = call_log.read_text(encoding="utf-8").splitlines()
        self.assertIn("tools/list", methods)
        self.assertNotIn("tools/call", methods)

    def test_changed_revision_fails_before_any_transport(self):
        log = self.base / "must-not-exist.log"
        fixture = self.base / "synthetic_mcp.py"
        fixture.write_text("open(" + repr(str(log)) + ", 'a').write('started')\n", encoding="utf-8")
        self.config["servers"][0]["argv"] = [fixture.as_posix()]
        self.write_config()
        env = {"MY_AGENT_MCP_CONFIG_FILE": str(self.config_path)}
        _, status = self.run_probe("status", env=env)
        self.config["servers"][0]["enabled"] = False
        self.write_config()
        code, result = self.run_probe("test", "--name", "local_demo", "--revision", status["revision"], env=env)
        self.assertEqual(code, 0)
        self.assertEqual(result, {"status": "changed"})
        self.assertFalse(log.exists())

    def test_unicode_and_leading_hyphen_alias_works_with_equals_syntax(self):
        call_log = self.base / "alias-methods.log"
        fixture = self.base / "alias_mcp.py"
        fixture.write_text(
            "import json,sys\n"
            "for line in sys.stdin:\n"
            " m=json.loads(line)\n"
            " if 'id' not in m: continue\n"
            " result={'protocolVersion':'2025-06-18','capabilities':{}} if m.get('method')=='initialize' else {'tools':[{'name':'echo'}]}\n"
            " print(json.dumps({'jsonrpc':'2.0','id':m['id'],'result':result}),flush=True)\n",
            encoding="utf-8")
        alias = "-服务工具"
        self.config["servers"][0].update(name=alias, argv=[str(fixture)])
        self.write_config()
        env = {"MY_AGENT_MCP_CONFIG_FILE": str(self.config_path)}
        _, status = self.run_probe("status", env=env)
        self.assertEqual(status["services"], [{"name": alias, "transport": "stdio"}])
        code, result = self.run_probe("test", f"--name={alias}", "--revision", status["revision"], env=env)
        self.assertEqual(code, 0)
        self.assertEqual(result, {"status": "connected", "tool_count": 1})

    def test_invalid_config_after_approval_returns_changed_without_details(self):
        self.write_config()
        env = {"MY_AGENT_MCP_CONFIG_FILE": str(self.config_path)}
        _, status = self.run_probe("status", env=env)
        self.config_path.write_text('{"enabled":true,"enabled":false}', encoding="utf-8")
        code, result = self.run_probe("test", "--name=local_demo", "--revision", status["revision"], env=env)
        self.assertEqual(code, 0)
        self.assertEqual(result, {"status": "changed"})
        self.assertNotIn(str(self.config_path), json.dumps(result))

    def test_unknown_service_and_bad_revision_do_not_connect(self):
        self.write_config()
        env = {"MY_AGENT_MCP_CONFIG_FILE": str(self.config_path)}
        code, result = self.run_probe("test", "--name", "not_configured", "--revision", "0" * 64, env=env)
        self.assertEqual(code, 0)
        self.assertEqual(result, {"status": "changed"})


if __name__ == "__main__":
    unittest.main()
