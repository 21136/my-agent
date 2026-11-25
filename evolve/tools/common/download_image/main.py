import json
import os
import sys
from pathlib import Path

_CORE = Path(__file__).resolve().parents[4] / "agent-core"
if str(_CORE) not in sys.path:
    sys.path.insert(0, str(_CORE))

from paths import AgentPaths
from tools.builtin.download_image import run


def _agent_root() -> Path:
    configured = os.environ.get("MY_AGENT_ROOT", "").strip()
    if configured:
        candidate = Path(configured).expanduser().resolve()
        marker = candidate / "evolve"
        if (marker / "_index.core.toml").is_file() or (marker / "_index.toml").is_file():
            return candidate
    for directory in (Path(__file__).resolve().parent, *Path(__file__).resolve().parents):
        marker = directory / "evolve"
        if (marker / "_index.core.toml").is_file() or (marker / "_index.toml").is_file():
            return directory
    raise RuntimeError("could not locate the bound Agent root")


def main() -> None:
    try:
        payload = json.loads(sys.stdin.read() or "{}")
        if type(payload) is not dict:
            raise ValueError("input must be an object")
        paths = AgentPaths.from_root(_agent_root())
        trusted_binding = payload.pop("_executor_confirmation_binding", None)
        if payload.get("action") == "download" and trusted_binding is None:
            print(json.dumps({"ok": False, "tool": "download_image", "data": None,
                              "truncated": False, "error": {"code": "permission_denied",
                              "message": "download requires an executor-confirmed host destination"},
                              "duration_ms": 0}, ensure_ascii=False))
            return
        result = run(payload, paths=paths, expected_binding=trusted_binding)
        print(json.dumps(result.to_dict(), ensure_ascii=False))
    except Exception as exc:
        print(json.dumps({"ok": False, "tool": "download_image", "data": None,
                          "truncated": False, "error": {"code": "download_failed",
                          "message": f"operation failed safely ({type(exc).__name__})"},
                          "duration_ms": 0}, ensure_ascii=False))


if __name__ == "__main__":
    main()
