import json
import sys
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from llm_models_api import dispatch_llm_keys_message
from llm_models import get_registry
from llm_role_model_preferences import dispatch_llm_role_models_message
from llm_routing import resolve_model_id_for_role
from llm_client import LLMClient
from paths import AgentPaths


@pytest.fixture
def paths(tmp_path):
    (tmp_path / "evolve").mkdir()
    (tmp_path / "evolve" / "_index.core.toml").touch()
    return AgentPaths.from_root(tmp_path)


def provider():
    model = dict(
        id="",
        model_id="abc/model",
        name="Example",
        enabled=True,
        supports_tool_call=False,
        supports_image_input=True,
        supports_reasoning=True,
        reasoning_effort="high",
        max_input_tokens=12000,
        max_output_tokens=777,
    )
    return dict(
        id="",
        name="测试厂商",
        base_url="https://example.invalid/v1/",
        icon="✦",
        protocol="openai",
        models=[model],
    )


def send(paths, action="save", **fields):
    events = dispatch_llm_keys_message(
        paths, dict(type="providers.manage", request_id="abc", action=action, **fields)
    )
    assert events[0]["request_id"] == "abc"
    assert "test-only-key" not in str(events)
    if action in ("save", "delete") and "error" not in events[0]:
        assert [e["type"] for e in events[1:]] == [
            "session.models",
            "llm_role_models.state",
        ]
    return events[0]


def test_roles_and_request(paths):
    result = send(paths, provider=provider(), api_key="test-only-key")
    assert "error" not in result, result
    row = result["providers"][0]
    assert row["configured"] and not row["readonly"]
    assert "test-only-key" not in (paths.data / "llm_providers.json").read_text("utf8")
    mid = row["models"][0]["id"]
    for role, route in [("main", "main_turn"), ("subagent", "explore")]:
        dispatch_llm_role_models_message(
            paths, dict(type="llm_role_models.set", role=role, model=mid)
        )
        assert resolve_model_id_for_role(route, paths=paths) == mid

    def respond(req):
        assert str(req.url) == "https://example.invalid/v1/chat/completions"
        assert req.headers["Authorization"] == "Bearer test-only-key"
        data = json.loads(req.content)
        assert data["model"] == "abc/model" and data["reasoning_effort"] == "high"
        assert data["max_tokens"] == 777 and "tools" not in data
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {"role": "assistant", "content": "ok"},
                        "finish_reason": "stop",
                    }
                ]
            },
        )

    with patch(
        "llm_client.make_httpx_client",
        return_value=httpx.Client(transport=httpx.MockTransport(respond)),
    ):
        LLMClient(paths=paths).chat(
            [{"role": "user", "content": "hi"}], model=mid, tools=[{}]
        )
    assert "error" in send(paths, "delete", id=row["id"])
    row["models"][0]["enabled"] = False
    assert "error" in send(paths, provider=row)


def test_discovery_and_update(paths):
    row = send(paths, provider=provider(), api_key="test-only-key")["providers"][0]
    with patch(
        "httpx.stream",
        return_value=httpx.Client(
            transport=httpx.MockTransport(
                lambda r: httpx.Response(
                    200, json={"data": [{"id": "y"}, {"id": "y"}, {"id": "x"}]}
                )
            )
        ).stream("GET", "https://example.invalid"),
    ) as call:
        assert send(paths, "discover", id=row["id"])["discovered"] == ["x", "y"]
        assert call.call_args.args[1] == "https://example.invalid/v1/models"
        assert not call.call_args.kwargs["follow_redirects"]
    row["base_url"] = "https://next.invalid"
    assert "error" in send(paths, provider=row)
    row["models"][0]["enabled"] = False
    mid = row["models"][0]["id"]
    result = send(paths, provider=row, api_key="replacement-key")
    assert result["providers"][0]["base_url"] == "https://next.invalid/v1"
    assert not get_registry(paths).get(mid)
    assert "test-only-key" not in (paths.data / "llm_secrets.json").read_text("utf8")
    assert "error" not in send(paths, "delete", id=row["id"])
    assert "replacement-key" not in (paths.data / "llm_secrets.json").read_text("utf8")


def test_invalid_and_legacy(paths):
    for addr in [
        "http://example.invalid",
        "https://name:pass@example.invalid",
        "https://example.invalid?key=bad",
    ]:
        assert "error" in send(paths, provider={**provider(), "base_url": addr})
    row = provider()
    row["models"] *= 2
    assert "error" in send(paths, provider=row)
    paths.data.mkdir(exist_ok=True, parents=True)
    old = paths.data / "llm_models.json"
    original = json.dumps(
        {
            "models": [
                dict(
                    id="legacy",
                    vendor="original",
                    baseUrl="https://legacy.invalid",
                    apiKey="test-only-key",
                )
            ]
        }
    )
    old.write_text(original)
    legacy = next(
        r for r in send(paths, "list")["providers"] if r["name"] == "original"
    )
    assert legacy["configured"] and legacy["readonly"]
    assert "error" in send(paths, provider=legacy)
    assert old.read_text() == original


def test_ws_route_and_corrupt_config(paths):
    import asyncio
    from types import SimpleNamespace
    from ws_api_handlers import WsApiHandlers
    from ws_routes import dispatch_protocol

    handler = WsApiHandlers()
    handler.paths = paths
    events = []
    message = dict(
        type="providers.manage", action="save", provider=provider(), request_id="route"
    )
    assert asyncio.run(
        dispatch_protocol(
            handler,
            message["type"],
            message,
            None,
            SimpleNamespace(emit=events.append),
            result_view_lease=None,
        )
    )
    assert events[0]["saved_id"] == events[0]["providers"][0]["id"]
    target = paths.data / "llm_providers.json"
    target.write_text("{")
    assert "error" in send(paths, provider=provider())
    assert target.read_text() == "{"
    assert get_registry(paths).get("0x567-pro")


def test_identity_and_protocol(paths):
    from llm_client import _apply_reasoning_effort_to_payload

    row = send(paths, provider={**provider(), "protocol": "deepseek"})["providers"][0]
    mid = row["models"][0]["id"]
    value = {}
    _apply_reasoning_effort_to_payload(value, "high", get_registry(paths).get(mid))
    assert value["thinking"]["type"] == "enabled"
    row["models"][0]["supports_reasoning"] = False
    row["name"] = "new name"
    row["models"][0]["model_id"] = "revised"
    assert send(paths, provider=row)["providers"][0]["models"][0]["id"] == mid
    value = {}
    _apply_reasoning_effort_to_payload(value, "high", get_registry(paths).get(mid))
    assert not value
    assert get_registry(paths).get(mid).provider_model == "revised"
    assert "error" in send(paths, provider={**provider(), "models": row["models"]})


def test_discover_draft_without_persistence(paths):
    with patch(
        "httpx.stream",
        return_value=httpx.Client(
            transport=httpx.MockTransport(
                lambda r: httpx.Response(200, json={"data": [{"id": "abc"}]})
            )
        ).stream("GET", "https://example.invalid"),
    ) as call:
        result = send(
            paths,
            "discover",
            base_url="https://example.invalid/v1",
            api_key="test-only-key",
        )
        assert result["discovered"] == ["abc"]
        assert call.call_args.args[1] == "https://example.invalid/v1/models"
        assert (
            call.call_args.kwargs["headers"]["Authorization"] == "Bearer test-only-key"
        )
    assert not (paths.data / "llm_providers.json").exists()
    assert not (paths.data / "llm_secrets.json").exists()
    row = send(paths, provider=provider(), api_key="test-only-key")["providers"][0]
    with patch("httpx.stream") as call:
        assert "error" in send(
            paths, "discover", id=row["id"], base_url="https://other.invalid"
        )
        call.assert_not_called()
