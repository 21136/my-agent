"""Desktop-managed Chat Completions services. Never return credentials to the UI."""

from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

import httpx

from llm_secrets import (
    clear_llm_secret,
    get_llm_secret,
    resolve_secret_source,
    set_llm_secret,
)


class Invalid(ValueError):
    pass


def _text(value, label, limit=160):
    if (
        not isinstance(value, str)
        or not value.strip()
        or len(value) > limit
        or not value.isprintable()
    ):
        raise Invalid(f"{label}为空、过长或含有无效字符")
    return value.strip()


def _url(value):
    raw = _text(value, "API 地址", 1024).rstrip("/")
    parts = urlsplit(raw)
    local = parts.hostname in ("localhost", "127.0.0.1", "::1")
    if (
        not parts.hostname
        or parts.username is not None
        or parts.query
        or parts.fragment
        or parts.scheme not in (("https", "http") if local else ("https",))
        or "\\" in raw
        or any(c.isspace() for c in raw)
        or parts.port == 0
    ):
        raise Invalid("请填写 HTTPS 地址，不含账号、参数或片段。本机服务可使用 HTTP。")
    root = raw.removesuffix("/chat/completions")
    return root if urlsplit(root).path else root + "/v1"


def _path(paths):
    return paths.data / "llm_providers.json"


def _read(paths):
    try:
        rows = json.loads(_path(paths).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as exc:
        raise Invalid("无法读取 llm_providers.json，已保留原文件") from exc
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise Invalid("厂商配置格式错误，已保留原文件")
    try:
        ids = set()
        slots = set()
        for row in rows:
            if (
                not re.fullmatch(r"LLM_SERVICE_[0-9a-f]{32}", row["slot"])
                or row["slot"] in slots
            ):
                raise Invalid("无效厂商密钥标识")
            slots.add(row["slot"])
            if not re.fullmatch("[0-9a-f]{32}", row["id"]) or row["id"] in ids:
                raise Invalid("无效厂商标识")
            ids.add(row["id"])
            for m in row["models"]:
                if not re.fullmatch("model-[0-9a-f]{32}", m["id"]) or m["id"] in ids:
                    raise Invalid("无效模型标识")
                ids.add(m["id"])
            if _normalize(row, row) != row:
                raise Invalid("厂商配置格式错误")
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise Invalid("llm_providers.json 内容无效，已保留原文件") from exc
    return rows


def _write(paths, rows):
    paths.data.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=paths.data, delete=False) as f:
        temp = Path(f.name)
    try:
        temp.write_text(
            json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        os.replace(temp, _path(paths))
    finally:
        temp.unlink(missing_ok=True)


def managed_entries(paths):
    from llm_models import ModelEntry

    try:
        rows = _read(paths)
    except Invalid:
        # Keep the desktop available so the management page can report the error.
        import logging

        logging.getLogger(__name__).warning(
            "Invalid llm_providers.json; managed models unavailable"
        )
        return
    for row in rows:
        for m in row["models"]:
            if m["enabled"]:
                yield ModelEntry(
                    id=m["id"],
                    name=m["name"],
                    vendor=row["name"],
                    base_url=row["base_url"],
                    provider_model=m["model_id"],
                    api_key_env=row["slot"],
                    protocol=row["protocol"],
                    max_input_tokens=m["max_input_tokens"],
                    max_output_tokens=m["max_output_tokens"],
                    supports_tool_call=m["supports_tool_call"],
                    supports_image_input=m["supports_image_input"],
                    supports_reasoning=m["supports_reasoning"],
                    reasoning_effort=m["reasoning_effort"],
                )


def _public(paths, rows):
    from llm_models import get_registry

    result = []
    for row in rows:
        source = resolve_secret_source(row["slot"], paths)
        result.append(
            {
                **{
                    k: row[k]
                    for k in ("id", "name", "icon", "protocol", "base_url", "models")
                },
                "configured": bool(source),
                "source": source or "",
                "readonly": False,
            }
        )
    groups = {}
    for entry in get_registry(paths).models:
        if entry.protocol:
            continue
        key = (entry.vendor, entry.base_url, entry.api_key_env)
        if key not in groups:
            addr = urlsplit(entry.chat_completions_url())
            safe = addr._replace(
                netloc=addr.netloc.split("@")[-1], query="", fragment=""
            ).geturl()
            groups[key] = dict(
                id=f"legacy-{len(groups)}",
                name=entry.vendor,
                icon="",
                readonly=True,
                protocol="deepseek"
                if entry.vendor.lower() in ("deepseek", "sophnet")
                else "openai",
                base_url=safe.removesuffix("/chat/completions"),
                configured=bool(entry.resolve_api_key(paths)),
                source="legacy",
                models=[],
            )
        groups[key]["models"].append(
            dict(
                id=entry.id,
                name=entry.name,
                model_id=entry.provider_model,
                max_input_tokens=entry.max_input_tokens,
                max_output_tokens=entry.max_output_tokens,
                supports_tool_call=entry.supports_tool_call,
                supports_image_input=entry.supports_image_input,
                supports_reasoning=entry.supports_reasoning,
                reasoning_effort="default",
                enabled=True,
            )
        )
    return result + list(groups.values())


def _normalize(raw, old):
    protocol = raw.get("protocol")
    if protocol not in ("openai", "deepseek"):
        raise Invalid("请选择受支持的接口协议")
    models = raw.get("models")
    if not isinstance(models, list) or len(models) > 2000:
        raise Invalid("单个厂商最多保存 2000 个模型")
    known = {m["id"] for m in old.get("models", [])}
    seen = set()
    clean = []
    for item in models:
        if not isinstance(item, dict):
            raise Invalid("无效模型配置")
        mid = item.get("id")
        if mid and mid not in known:
            raise Invalid("模型已变更，请刷新后重试")
        if mid:
            known.remove(mid)
        remote = _text(item.get("model_id"), "模型 ID", 256)
        if remote in seen:
            raise Invalid("同一厂商下模型 ID 不能重复")
        seen.add(remote)
        model = dict(
            id=mid or "model-" + uuid4().hex,
            model_id=remote,
            name=_text(item.get("name") or remote, "模型名称", 256),
        )
        for key in ("max_input_tokens", "max_output_tokens"):
            n = item.get(key)
            if type(n) is not int or not 1 <= n <= 100_000_000:
                raise Invalid("上下文和输出上限必须是正整数，最大一亿")
            model[key] = n
        for key in (
            "enabled",
            "supports_tool_call",
            "supports_image_input",
            "supports_reasoning",
        ):
            if type(item.get(key)) is not bool:
                raise Invalid("模型能力配置无效")
            model[key] = item[key]
        effort = item.get("reasoning_effort")
        if effort not in ("default", "low", "medium", "high"):
            raise Invalid("推理强度无效")
        model["reasoning_effort"] = effort if model["supports_reasoning"] else "default"
        clean.append(model)
    return dict(
        id=old.get("id") or uuid4().hex,
        name=_text(raw.get("name"), "厂商名称"),
        icon=_text(raw.get("icon") or "✦", "图标", 32),
        protocol=protocol,
        base_url=_url(raw.get("base_url")),
        models=clean,
        slot=old.get("slot") or "LLM_SERVICE_" + uuid4().hex,
    )


def _probe(base_url, key):
    key = _text(key, "API Key", 8192)
    if not key.isascii():
        raise Invalid("API Key 含无效字符")
    url = base_url + "/models"
    try:
        with httpx.stream(
            "GET",
            url,
            headers={"Authorization": "Bearer " + key},
            timeout=10,
            follow_redirects=False,
        ) as response:
            if response.status_code != 200:
                raise Invalid(
                    f"模型列表接口返回 HTTP {response.status_code}，请核对地址、权限或手动添加模型"
                )
            data = bytearray()
            for chunk in response.iter_bytes():
                data.extend(chunk)
                if len(data) > 4_000_000:
                    raise Invalid("模型列表过大，请手动添加")
        payload = json.loads(data)
    except httpx.HTTPError as exc:
        raise Invalid("连接失败，请检查服务地址、网络及证书") from exc
    except ValueError as exc:
        if isinstance(exc, Invalid):
            raise
        raise Invalid("模型列表接口未返回 JSON，请检查 API 地址") from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
        raise Invalid("未找到兼容的模型列表，请手动添加")
    return sorted(
        {
            _text(m["id"], "模型 ID", 256)
            for m in payload["data"]
            if isinstance(m, dict)
            and isinstance(m.get("id"), str)
            and key not in m["id"]
        }
    )


def _change(paths, rows, message):
    from llm_role_model_preferences import load_role_model_preferences

    raw = message.get("provider") if message["action"] == "save" else message
    if not isinstance(raw, dict):
        raise Invalid("缺少厂商信息")
    old = next((r for r in rows if r["id"] == raw.get("id")), {})
    if not old and (raw.get("id") or message["action"] == "delete"):
        raise Invalid("原有配置只读或厂商不存在")
    new = _normalize(raw, old) if message["action"] == "save" else {}
    if new and any(
        r != old and r["name"].casefold() == new["name"].casefold() for r in rows
    ):
        raise Invalid("该厂商名称已存在，请使用不同的名称")
    retired = {m["id"] for m in old.get("models", [])} - {
        m["id"] for m in new.get("models", []) if m["enabled"]
    }
    if retired.intersection(load_role_model_preferences(paths).values()):
        raise Invalid("请先切换正在使用该模型的主代理或子代理")
    key = message.get("api_key") if new else None
    if (
        new
        and old
        and old["base_url"] != new["base_url"]
        and resolve_secret_source(old["slot"], paths)
        and not key
    ):
        raise Invalid("服务地址变更，请重新输入 API Key")
    if key:
        key = _text(key, "API Key", 8192)
        if not key.isascii():
            raise Invalid("API Key 含无效字符")
        new["slot"] = "LLM_SERVICE_" + uuid4().hex
        set_llm_secret(paths, new["slot"], key)
    updated = [new if r == old else r for r in rows if r != old or new]
    if not old:
        updated.append(new)
    try:
        _write(paths, updated)
    except OSError:
        if key:
            clear_llm_secret(paths, new["slot"])
        raise
    if old and old["slot"] != new.get("slot"):
        clear_llm_secret(paths, old["slot"])
    return updated, new.get("id")


def dispatch(paths, message):
    from llm_models import invalidate_registry_cache, models_list_event
    from llm_role_model_preferences import _LOCK, dispatch_llm_role_models_message

    event = dict(
        type="providers.state", request_id=message.get("request_id"), providers=[]
    )
    action = message.get("action")
    try:
        with _LOCK:
            rows = _read(paths)
            if action in ("save", "delete"):
                rows, saved_id = _change(paths, rows, message)
                if saved_id:
                    event["saved_id"] = saved_id
                invalidate_registry_cache()
                event["providers"] = _public(paths, rows)
                event["message"] = "已保存" if action == "save" else "已删除"
                return [
                    event,
                    models_list_event(paths),
                    *dispatch_llm_role_models_message(
                        paths, {"type": "llm_role_models.get"}
                    ),
                ]
            event["providers"] = _public(paths, rows)
        if action in ("test", "discover"):
            row = next((r for r in rows if r["id"] == message.get("id")), None)
            if action == "discover" and ("base_url" in message or "api_key" in message):
                # Draft credentials are never stored or resolved from a saved slot.
                ids = _probe(_url(message.get("base_url")), message.get("api_key"))
            elif row:
                key = os.getenv(row["slot"]) or get_llm_secret(row["slot"], paths)
                ids = _probe(row["base_url"], key)
            else:
                raise Invalid("请填写 API 地址和密钥")
            event["message"] = f"模型列表接口连接成功，返回 {len(ids)} 个模型"
            if action == "discover":
                event["discovered"] = ids
        elif action != "list":
            raise Invalid("未知厂商管理操作")
    except Invalid as exc:
        event["error"] = str(exc)
    except (ValueError, TypeError, KeyError, OSError, httpx.InvalidURL):
        event["error"] = "无法处理厂商配置，请检查地址和本机配置文件"
    return [event]
