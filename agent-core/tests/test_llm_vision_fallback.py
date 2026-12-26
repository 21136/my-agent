from __future__ import annotations

from llm_client import resolve_session_model, resolve_vision_model_entry
from llm_models import ModelEntry, ModelRegistry


def model(model_id: str, *, image: bool, key: str = "configured") -> ModelEntry:
    return ModelEntry(
        id=model_id,
        name=model_id,
        vendor="fixture",
        base_url="https://fixture.invalid",
        provider_model=f"provider-{model_id}",
        api_key=key,
        supports_image_input=image,
    )


def registry(*entries: ModelEntry) -> ModelRegistry:
    return ModelRegistry(tuple(entries), "main-chat", "main-coding", {})


def test_vision_fallback_prefers_credentialed_0x567_flash(monkeypatch):
    flash = model("0x567-flash", image=True)
    another = model("a-vision", image=True)
    primary = model("main-chat", image=False)
    reg = registry(another, primary, flash)
    monkeypatch.setattr("llm_client.get_registry", lambda *_args: reg)

    selected = resolve_vision_model_entry()

    assert selected is flash
    assert resolve_session_model() == "main-chat"


def test_vision_fallback_skips_unconfigured_and_nonvision_models(monkeypatch):
    flash_without_key = model("0x567-flash", image=True, key="")
    nonvision = model("a-chat", image=False)
    fallback = model("z-vision", image=True)
    reg = registry(flash_without_key, nonvision, fallback)
    monkeypatch.setattr("llm_client.get_registry", lambda *_args: reg)

    assert resolve_vision_model_entry() is fallback
    assert resolve_session_model() == "main-chat"


def test_vision_fallback_returns_none_when_no_usable_visual_credentials(monkeypatch):
    reg = registry(model("main-chat", image=False), model("vision-empty", image=True, key=""))
    monkeypatch.setattr("llm_client.get_registry", lambda *_args: reg)

    assert resolve_vision_model_entry() is None
    assert resolve_session_model() == "main-chat"
