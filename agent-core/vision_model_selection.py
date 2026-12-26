"""Select a configured vision-capable chat model without changing main routing."""

from __future__ import annotations

from dataclasses import dataclass

from llm_models import ModelEntry, ModelRegistry, get_registry
from paths import AgentPaths


@dataclass(frozen=True, slots=True)
class VisionModelSelection:
    """Result of vision-model selection; ``model_id`` is ``None`` if unavailable."""

    model_id: str | None
    model_entry: ModelEntry | None
    reason: str = ""


def select_vision_model(
    current_model_id: str,
    *,
    paths: AgentPaths | None = None,
    registry: ModelRegistry | None = None,
) -> VisionModelSelection:
    """Choose a credentialed vision model, preferring current then 0x567-flash.

    This is deliberately independent of main-turn routing: the returned model is
    only for the pending visual request and never persists a preference.
    """
    reg = registry or get_registry(paths)
    current = reg.resolve(current_model_id) if isinstance(current_model_id, str) else None
    # The main turn is already configured and actively selected; preserve it for
    # compatibility with injected/simulated clients even when credentials are opaque.
    if current is not None and current.supports_image_input:
        return VisionModelSelection(current.id, current)
    candidates = [
        entry for entry in reg.models
        if entry.supports_image_input
    ]
    candidates.sort(key=lambda entry: (entry.id != "0x567-flash", entry.id))
    for entry in candidates:
        try:
            configured = bool(entry.resolve_api_key(paths))
        except Exception:
            configured = False
        if configured:
            return VisionModelSelection(entry.id, entry)
    return VisionModelSelection(
        None,
        None,
        "没有已配置凭据的可用视觉模型；图片未发送。请配置视觉模型凭据后重试。",
    )
