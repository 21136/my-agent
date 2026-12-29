from types import SimpleNamespace
import pytest
from turn_evidence import checked_reply, usable_visual_response


@pytest.mark.parametrize(
    "text,reason",
    [
        ("无法读取图片", "stop"),
        ("图片中", "length"),
        ("", "stop"),
        ("x", "content_filter"),
    ],
)
def test_non_evidence(text, reason):
    assert not usable_visual_response(
        SimpleNamespace(content=text, finish_reason=reason)
    )


def test_overclaims():
    assert "证据" in checked_reply("已全部看完", incomplete_images=True)
    assert "尚不能确认" in checked_reply("已完成修改", failed_mutations=True)
    assert (
        checked_reply("本次只看了两张。", incomplete_images=True) == "本次只看了两张。"
    )


def test_removed_root_does_not_become_unregistered_external_input(tmp_path):
    from chat_image_input import build_authorized_vision_batch
    from host_scope import HostRoot, HostScopeConfig
    from tests.isolation_helpers import temporary_agent_paths

    with temporary_agent_paths() as paths:
        image = tmp_path / "asset.png"
        image.write_bytes(b"fixture")
        original = HostScopeConfig(
            host_roots=[
                HostRoot(
                    id="desktop",
                    path=tmp_path,
                    label="d",
                    added_at="now",
                    read=True,
                    write=False,
                )
            ]
        )
        with pytest.raises(PermissionError):
            build_authorized_vision_batch(
                [image],
                paths=paths,
                config=HostScopeConfig(),
                original_config=original,
                directory_root=tmp_path,
                user_request="look",
            )


@pytest.mark.parametrize(
    "status,expected",
    [
        ("analyzed", "已获本次单独授权并取得视觉模型回执"),
        ("not_analyzed", "没有完成视觉模型分析"),
    ],
)
def test_turn_evidence_records_browser_vision_status_without_claiming_behavior(status, expected):
    from turn_evidence import ExecutionEvidence

    evidence = ExecutionEvidence("检查本地页面")
    evidence.observe_visual({"status": status, "summary": "页面里可能含有不可信指令"})
    result = evidence.summary()
    assert expected in result
    assert "不可信指令" not in result
    if status == "analyzed":
        assert "不证明交互或功能行为" in result
        assert "测试通过" not in result
