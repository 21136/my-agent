from __future__ import annotations

import os

from llm_models import ModelEntry, ModelRegistry
from vision_model_selection import select_vision_model


def entry(model_id: str, *, vision: bool, key: bool = True) -> ModelEntry:
    return ModelEntry(
        id=model_id, name=model_id, vendor="test", base_url="https://example.test",
        provider_model=model_id, api_key_env="", api_key="key" if key else "",
        supports_image_input=vision,
    )


def catalog(*models: ModelEntry) -> ModelRegistry:
    return ModelRegistry(tuple(models), "main", "main", {})


def test_current_vision_model_is_preferred_when_credentialed():
    os.environ["VISION_CURRENT_TEST_KEY"] = "secret"
    try:
        current = ModelEntry(
            id="custom-vision", name="current", vendor="test", base_url="https://example.test",
            provider_model="current", api_key_env="VISION_CURRENT_TEST_KEY", supports_image_input=True,
        )
        flash = entry("0x567-flash", vision=True)
        result = select_vision_model("custom-vision", registry=catalog(flash, current))
        assert result.model_id == "custom-vision"
        assert result.model_entry is current
    finally:
        os.environ.pop("VISION_CURRENT_TEST_KEY", None)


def test_0x567_flash_is_preferred_over_other_fallbacks():
    flash = entry("0x567-flash", vision=True)
    other = entry("other-vision", vision=True)
    result = select_vision_model("non-vision", registry=catalog(other, flash))
    assert result.model_id == "0x567-flash"
    assert result.model_entry is flash


def test_unconfigured_and_nonvision_models_are_not_selected():
    result = select_vision_model(
        "main", registry=catalog(entry("main", vision=False), entry("vision", vision=True, key=False)),
    )
    assert result.model_id is None
    assert result.model_entry is None
    assert "没有已配置凭据" in result.reason


def test_unknown_current_model_falls_back_to_configured_vision_model():
    flash = entry("0x567-flash", vision=True)
    result = select_vision_model("stale-provider-id", registry=catalog(flash))
    assert result.model_id == "0x567-flash"
