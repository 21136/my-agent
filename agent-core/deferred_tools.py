"""Per-loop schema projection. Discovery never grants a capability."""
from __future__ import annotations

from tools.schema import ToolErrorCode, tool_fail, tool_ok

MEDIA = frozenset({"show_images", "generate_image", "generate_video", "understand_video"})
LOADER = "load_tools"


class DeferredTools:
    def __init__(self):
        self.loaded: set[str] = set()

    def project(self, tools):
        if not tools:
            return tools
        pending = sorted({t["function"]["name"] for t in tools} & MEDIA - self.loaded)
        if not pending:
            return tools
        loader = {"type": "function", "function": {
            "name": LOADER,
            "description": "单独调用以加载所需的图片或视频工具定义。下一轮按原权限调用；加载本身不会执行或付费。",
            "parameters": {"type": "object", "additionalProperties": False, "required": ["names"],
                           "properties": {"names": {"type": "array", "minItems": 1,
                               "items": {"type": "string", "enum": pending}}}},
        }}
        return [t for t in tools if t["function"]["name"] not in pending] + [loader]

    def load(self, args, offered):
        # Validate against this request, not a registry or an earlier wider scope.
        pending = next((t["function"]["parameters"]["properties"]["names"]["items"]["enum"]
                        for t in offered or () if t["function"]["name"] == LOADER), ())
        names = args.get("names")
        if (set(args) != {"names"} or type(names) is not list or not 0 < len(names) <= len(pending)
                or any(type(n) is not str or n not in pending for n in names) or len(set(names)) != len(names)):
            return tool_fail(LOADER, ToolErrorCode.VALIDATION_ERROR, "只能加载当前列出的工具，未执行任何操作。")
        self.loaded.update(names)
        return tool_ok(LOADER, {"loaded": names, "executed": False})
