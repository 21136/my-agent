"""Safe, isolated MCP Settings status and explicit discovery probe."""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

from mcp_client import McpClientError, _valid_server_name, load_mcp_config_snapshot, mcp_operation


def _status(root: Path) -> dict[str, Any]:
    try:
        config, revision = load_mcp_config_snapshot(root)
    except McpClientError:
        return {"status": "invalid", "services": []}
    if revision is None:
        return {"status": "not_configured", "services": []}
    services = [{"name": server["name"], "transport": server["transport"]}
                for server in config["servers"] if server.get("enabled", True)]
    if not config["enabled"] or not services:
        return {"status": "disabled", "services": []}
    return {"status": "configured", "services": services, "revision": revision}


def _test(root: Path, name: str, expected_revision: str) -> dict[str, Any]:
    try:
        config, revision = load_mcp_config_snapshot(root)
    except McpClientError:
        return {"status": "changed"}
    if revision is None or revision != expected_revision:
        return {"status": "changed"}
    if not config["enabled"]:
        return {"status": "failed"}
    server = next((entry for entry in config["servers"] if entry["name"] == name), None)
    if server is None or not server.get("enabled", True):
        return {"status": "failed"}
    result = mcp_operation(config, "list_tools", name)
    if not result.get("ok"):
        return {"status": "failed"}
    tools = result.get("data", {}).get("tools")
    if not isinstance(tools, list):
        return {"status": "failed"}
    return {"status": "connected", "tool_count": len(tools)}


class _JsonArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise ValueError("invalid arguments")


def main(argv: list[str] | None = None) -> int:
    parser = _JsonArgumentParser(add_help=False)
    parser.add_argument("--root", required=True)
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("status", add_help=False)
    test_parser = subparsers.add_parser("test", add_help=False)
    test_parser.add_argument("--name", required=True)
    test_parser.add_argument("--revision", required=True)
    try:
        args = parser.parse_args(argv)
        root = Path(args.root)
        if args.command == "status":
            payload = _status(root)
        elif not _valid_server_name(args.name) or not re.fullmatch(r"[0-9a-f]{64}", args.revision):
            payload = {"status": "failed"}
        else:
            payload = _test(root, args.name, args.revision)
    except Exception:
        payload = {"status": "failed"}
    sys.stdout.write(json.dumps(payload, separators=(",", ":"), ensure_ascii=True) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
