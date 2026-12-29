from pathlib import Path
from dataclasses import replace
import os
import sys
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from self_evolution_draft_apply import apply_draft, is_applied, is_processed


def receipt(changes, rid="11111111-1111-4111-8111-111111111111"):
    from self_evolution_preview_receipts import PreviewReceipt
    return PreviewReceipt(rid, '20261229-c0dec018', 'UI', changes, isolated=True)


def test_apply_and_undo_are_exact_and_keep_backup(tmp_path):
    root = tmp_path / "stable"
    target = root / "desktop/src/sample.ts"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"old\n")
    r = receipt({"desktop/src/sample.ts": (b"old\n", b"new\n")})
    shown = []
    assert "已采用" in apply_draft(root, r, undo=False, confirmed=lambda d: shown.append(d) or True, cancelled=lambda: False)
    assert target.read_bytes() == b"new\n" and "-old" in shown[0] and "+new" in shown[0]
    assert is_applied(root, r)
    assert "已撤回" in apply_draft(root, r, undo=True, confirmed=lambda d: True, cancelled=lambda: False)
    assert target.read_bytes() == b"old\n"
    assert not is_applied(root, r)
    assert list((root / ".self-evolution-draft-apply").glob("*.bak"))


def test_refusal_and_concurrent_change_do_not_write(tmp_path):
    root = tmp_path / "stable"
    f = root / "desktop/src/a.css"
    f.parent.mkdir(parents=True)
    f.write_bytes(b"a")
    r = receipt({"desktop/src/a.css": (b"a", b"b")})
    assert "未确认" in apply_draft(root, r, undo=False, confirmed=lambda _: False, cancelled=lambda: False)
    assert f.read_bytes() == b"a"
    def confirm(_):
        f.write_bytes(b"racer")
        return True
    try:
        apply_draft(root, r, undo=False, confirmed=confirm, cancelled=lambda: False)
    except RuntimeError as exc:
        assert "并发修改" in str(exc)
    else:
        assert False, "concurrent mutation was not rejected"
    assert f.read_bytes() == b"racer"


def test_scope_symlinks_and_hardlinks_rejected(tmp_path):
    root = tmp_path / "stable"
    src = root / "desktop/src"
    src.mkdir(parents=True)
    (src / "real.ts").write_bytes(b"x")
    try:
        (src / "link.ts").symlink_to(src / "real.ts")
    except OSError:
        pytest.skip("Windows symlink privilege unavailable")
    r = receipt({"desktop/src/link.ts": (b"x", b"y")})
    with pytest.raises(ValueError):
        apply_draft(root, r, undo=False, confirmed=lambda _: True, cancelled=lambda: False)
    r = receipt({"agent-core/a.py": (b"x", b"y")})
    try:
        apply_draft(root, r, undo=False, confirmed=lambda _: True, cancelled=lambda: False)
    except ValueError:
        pass
    else:
        assert False, "out-of-scope path was accepted"


def test_new_and_deleted_files_round_trip(tmp_path):
    root = tmp_path / "stable"
    (root / "desktop/src").mkdir(parents=True)
    r = receipt({"desktop/src/new.ts": (None, b"new"), "desktop/src/gone.css": (b"gone", None)})
    (root / "desktop/src/gone.css").write_bytes(b"gone")
    apply_draft(root, r, undo=False, confirmed=lambda _: True, cancelled=lambda: False)
    assert (root / "desktop/src/new.ts").read_bytes() == b"new"
    assert not (root / "desktop/src/gone.css").exists()
    apply_draft(root, r, undo=True, confirmed=lambda _: True, cancelled=lambda: False)
    assert not (root / "desktop/src/new.ts").exists()
    assert (root / "desktop/src/gone.css").read_bytes() == b"gone"


def test_hardlink_and_partial_write_failure_are_safe(tmp_path, monkeypatch):
    import self_evolution_draft_apply as module
    root = tmp_path / "stable"
    src = root / "desktop/src"
    src.mkdir(parents=True)
    (src / "one.ts").write_bytes(b"one-old")
    (src / "two.css").write_bytes(b"two-old")
    (src / "hard.ts").hardlink_to(src / "one.ts")
    with pytest.raises(ValueError):
        apply_draft(root, receipt({"desktop/src/hard.ts": (b"one-old", b"bad")}), undo=False, confirmed=lambda _: True, cancelled=lambda: False)
    (src / "hard.ts").unlink()
    r = receipt({"desktop/src/one.ts": (b"one-old", b"one-new"), "desktop/src/two.css": (b"two-old", b"two-new")})
    original = module._atomic
    failed = {"done": False}
    def fail_second(path, data, mode=0o644):
        if path.name == "two.css" and data == b"two-new" and not failed["done"]:
            failed["done"] = True
            raise OSError("injected replacement failure")
        return original(path, data, mode)
    monkeypatch.setattr(module, "_atomic", fail_second)
    with pytest.raises(OSError, match="injected"):
        apply_draft(root, r, undo=False, confirmed=lambda _: True, cancelled=lambda: False)
    assert (src / "one.ts").read_bytes() == b"one-old"
    assert (src / "two.css").read_bytes() == b"two-old"



def test_cannot_apply_shared_receipt(tmp_path):
    r = receipt({'desktop/src/sample.ts': (None, b'new')})
    with pytest.raises(ValueError):
        apply_draft(tmp_path, replace(r, isolated=False), undo=False, confirmed=lambda _: True, cancelled=lambda: False)
