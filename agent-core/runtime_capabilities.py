"""Compact, evidence-based runtime capability context for one model call."""
from __future__ import annotations
import importlib.util
import shutil
import sys
from pathlib import Path
from typing import Any


def _names(schemas: Any) -> set[str]:
    if not isinstance(schemas, (list, tuple)):
        return set()
    names: set[str] = set()
    for item in schemas:
        if isinstance(item, dict) and isinstance(item.get("function"), dict):
            name = item["function"].get("name")
            if isinstance(name, str) and name.strip():
                names.add(name.strip())
    return names


def _get(obj: Any, name: str, default: Any = None) -> Any:
    try:
        return getattr(obj, name, default)
    except Exception:
        return default


def runtime_capability_summary(session: Any, executor: Any, offered_tools: Any, all_tools: Any) -> str:
    """Describe actual current modes, host grants, and schema-backed tool availability."""
    try:
        ex = _get(executor, "session")
        turn_mode = _get(_get(session, "meta"), "turn_mode", _get(ex, "turn_mode", "unknown"))
        intent = str(_get(ex, "ordinary_work_intent", "unknown") or "unknown")
        offered, known = _names(offered_tools), _names(all_tools)
        mode = {"agent": "动手", "ask": "仅讨论"}.get(str(turn_mode), "未知")
        intent_label = {"execute": "执行", "read_only": "只读", "plan_only": "仅规划"}.get(intent, intent[:24])

        approval = "unknown"
        try:
            from approval_preferences import active_approval_mode
            approval = active_approval_mode()
        except Exception:
            approval = "unknown"
        approval_label = {"manual": "逐项确认", "auto": "受限自动", "full": "较宽自动", "unrestricted": "全局免逐次审批（不扩大目录授权）"}.get(str(approval), "未知（按保守策略）")

        # Read host scope on every summary; only ids and booleans are model-visible.
        roots: list[str] = []
        host_status = "托管主机权限：不可读取"
        paths = _get(session, "paths")
        if paths is not None:
            try:
                from host_scope import load_host_scope
                scope = load_host_scope(paths)
                roots = [f"{root.id}(读{'✓' if root.read else '—'}/写{'✓' if root.write else '—'}/执行{'✓' if root.execute else '—'})"
                         for root in scope.host_roots]
                host_status = "托管主机权限：" + (", ".join(roots) if roots else "无已配置主机根")
            except Exception:
                host_status = "托管主机权限：读取异常，按未授权处理"

        loader = "load_tools" in offered
        loadable: list[str] = []
        if loader and isinstance(offered_tools, (list, tuple)):
            for item in offered_tools:
                fn = item.get("function") if isinstance(item, dict) else None
                if not isinstance(fn, dict) or fn.get("name") != "load_tools":
                    continue
                params = fn.get("parameters", {})
                props = params.get("properties", {}) if isinstance(params, dict) else {}
                names_schema = props.get("names", {}) if isinstance(props, dict) else {}
                items_schema = names_schema.get("items", {}) if isinstance(names_schema, dict) else {}
                enum = items_schema.get("enum", ()) if isinstance(items_schema, dict) else ()
                if isinstance(enum, (list, tuple)):
                    loadable = sorted({name for name in enum if isinstance(name, str) and name})
                break
        visible = sorted(offered & {"read_file", "list_dir", "write_text", "patch_file", "run_command", "run_evolved", "verify_related_changes", "verify_local_web", "mcp"})
        allowed = _get(ex, "allowed_evolved")
        registry = _get(executor, "registry")
        routes = []
        if "run_evolved" in offered and registry is not None:
            routes = [name for name in ("create_directory", "create_file", "append_file", "rename_entry", "file_info")
                      if (allowed is None or name in allowed) and registry.get_evolved(name) is not None]
        tool_status = "可见:" + (",".join(visible) if visible else "无")
        if routes:
            tool_status += "；run_evolved(tool_name,arguments)支持:" + ",".join(routes)
        if roots:
            tool_status += "；路径host:<id>/名称"
            if "run_command" in offered:
                tool_status += "；仅执行✓可用working_dir=host:<id>/子目录，仅前台"
        if loader:
            tool_status += "；按需可加载:" + (",".join(loadable) if loadable else "无已知项")
        if all_tools is None:
            tool_status += "；全量工具目录未知"
        elif not loader:
            absent = sorted(known - offered)
            tool_status += "；未提供schema不可调用" + ((":" + ",".join(absent)) if absent else "")

        on_windows = sys.platform == "win32"
        runtime_python = f"Python{sys.version_info.major}.{sys.version_info.minor}"
        shells = []
        if on_windows:
            if shutil.which("powershell"):
                shells.append("Windows PowerShell")
            if shutil.which("pwsh"):
                shells.append("PowerShell 7")
        elif shutil.which("bash"):
            shells.append("bash")
        commands = [
            ("Python", any(shutil.which(x) for x in ("python", "python3", "py"))),
            ("Node", bool(shutil.which("node"))),
            ("npm", bool(shutil.which("npm"))),
            ("Git", bool(shutil.which("git"))),
        ]
        found = [name for name, available in commands if available]
        modules = [name for name in ("pytest", "playwright")
                   if importlib.util.find_spec(name) is not None]
        project_deps = ""
        root = _get(paths, "agent_root") if paths is not None else None
        if isinstance(root, (str, Path)):
            desktop_modules = Path(root) / "desktop" / "node_modules"
            project_deps = "；Desktop的node_modules=" + ("存在" if desktop_modules.is_dir() else "未发现")
        platform_name = "Windows" if on_windows else "macOS" if sys.platform == "darwin" else "Linux/Unix"
        env = f"本机：{platform_name}/{runtime_python}；Shell=" + ("/".join(shells) if shells else "未发现")
        env += "；PATH=" + (",".join(found) if found else "未发现")
        env += "；Agent Python包=" + (",".join(modules) if modules else "无pytest/playwright")
        if project_deps:
            env += project_deps
        env += "；仅检测，未运行"
        search = "网页搜索：" + ("web_search已提供" if "web_search" in offered else "web_search未提供" if "web_search" in known else "无web_search schema证据")
        blocked = _get(ex, "blocked_tools", ())
        if blocked:
            tool_status += f"；屏蔽{len(blocked)}项"
        mcp = "MCP入口已提供，连接未验证" if "mcp" in offered else "未提供MCP入口"
        result = f"运行时：{mode}；工作意图：{intent_label}；审批：{approval_label}\n常用工具{tool_status}\n{env}；{search}；{mcp}\n{host_status}"
        if len(result) > 600:
            return result[:574].rsplit(", ", 1)[0] + "…（清单有省略，未列出不代表无权限）"
        return result
    except Exception:
        return "运行时能力状态读取异常；按当前明确授权执行，不推断未提供的能力。"
