"""Conservative output checks for incomplete visual work and failed mutations."""

import re


_ALL_IMAGES = re.compile(
    r"(?:全部|所有|每一?张|都|全).{0,12}(?:看完|看过|读完|识别完|分析完)|"
    r"(?:看完|读完|看过|分析完).{0,10}(?:所有|全部|每一?张)|"
    r"(?:reviewed|read|seen|analyzed|inspected) (?:all|every)\b",
    re.I,
)
_DONE = re.compile(
    r"^(?:好的[，, ]*)?(?:已(?:经)?(?:全部)?(?:完成|成功|修复|写入|修改|保存)|搞定了|任务完成|done\b|completed\b)",
    re.I,
)


def usable_visual_response(response):
    text = getattr(response, "content", None)
    if (
        not isinstance(text, str)
        or not text.strip()
        or getattr(response, "tool_calls", None)
    ):
        return False
    if getattr(response, "finish_reason", None) in {
        "length",
        "content_filter",
        "error",
        "cancelled",
    }:
        return False
    return not re.search(
        r"^(?:抱歉[，, ]*)?(?:我)?(?:无法|不能|没有办法)(?:查看|看到|读取|访问|识别)(?:这|该|所|图)|^I (?:cannot|can't) (?:see|view|access) ",
        text.strip(),
        re.I,
    )


def checked_reply(text, *, incomplete_images=False, failed_mutations=False):
    if incomplete_images and _ALL_IMAGES.search(text):
        return "本轮没有足够证据确认全部图片已看完。请以实际批次记录为准。"
    if failed_mutations and _DONE.search(text.lstrip(" *#")):
        return "本轮有操作失败或结果未能验证，尚不能确认任务完成。"
    return text


def record_native_images(request, images, response, model):
    """Fingerprint only actual current-message image blocks, without reopening files."""
    import base64
    import hashlib
    from host_scope import HostScopeError
    from paths import PathError

    request["native_recorded"] = True
    rows = request.setdefault("receipts", [])
    for ref in request.get("native_refs", []):
        if ref not in images:
            continue
        try:
            path = (
                request["paths"]
                .resolve_under_agent(ref, must_exist=True)
                .resolve(strict=True)
            )
            if request.get("directory_root") is None:
                request["directory_root"] = path.parent
            root = request["directory_root"]
            digest = hashlib.sha256(
                base64.b64decode(images[ref].split(",", 1)[1], validate=True)
            ).hexdigest()
        except (OSError, ValueError, IndexError, HostScopeError, PathError):
            continue
        rows.append(
            dict(
                path=path.relative_to(root).as_posix()
                if path.is_relative_to(root)
                else ref,
                status="responded" if usable_visual_response(response) else "failed",
                batch=0,
                model=model,
                sha256=digest,
            )
        )
