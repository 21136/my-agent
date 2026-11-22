from __future__ import annotations

import concurrent.futures
import json
import sys
import uuid
from pathlib import Path

import pytest

_CORE = Path(__file__).resolve().parents[1]
if str(_CORE) not in sys.path:
    sys.path.insert(0, str(_CORE))

from self_evolution_preview_receipts import PreviewReceiptStore, PreviewReceiptError


def _store(tmp_path):
    storage = tmp_path / "data"
    sandbox = tmp_path / "sandbox"
    storage.mkdir()
    sandbox.mkdir()
    return PreviewReceiptStore(storage, sandbox), storage, sandbox


def test_records_exact_bytes_and_survives_store_reopen(tmp_path):
    store, storage, sandbox = _store(tmp_path)
    target = sandbox / "agent-core" / "module.py"
    target.parent.mkdir()
    target.write_bytes(b"preview bytes\x00")

    receipt = store.record(
        "session-a", "Improve module", {"agent-core/module.py": (b"before", b"preview bytes\x00")}
    )

    assert uuid.UUID(receipt.receipt_id).version == 4
    assert receipt.session_id == "session-a"
    assert receipt.title == "Improve module"
    assert receipt.changes == {"agent-core/module.py": (b"before", b"preview bytes\x00")}
    reopened = PreviewReceiptStore(storage, sandbox)
    assert reopened.latest("session-a") == receipt
    assert reopened.get("session-a", receipt.receipt_id) == receipt
    assert reopened.get("other-session", receipt.receipt_id) is None


def test_followups_consolidate_net_bytes_and_preserve_initial_before(tmp_path):
    store, _, sandbox = _store(tmp_path)
    target = sandbox / "src.py"
    target.write_bytes(b"turn one")
    first = store.record("s", "One preview", {"src.py": (b"original", b"turn one")})
    target.write_bytes(b"turn two")

    continued = store.record("s", "One preview", {"src.py": (b"turn one", b"turn two")})

    assert continued.receipt_id == first.receipt_id
    assert continued.changes["src.py"] == (b"original", b"turn two")


def test_record_rejects_followup_when_current_bytes_do_not_match_claimed_before(tmp_path):
    store, _, sandbox = _store(tmp_path)
    target = sandbox / "src.py"
    target.write_bytes(b"preview")
    first = store.record("s", "Preview", {"src.py": (b"unexpected external edit", b"preview")})
    target.write_bytes(b"raced bytes")

    with pytest.raises(PreviewReceiptError):
        store.record("s", "Preview", {"src.py": (b"preview", b"next")}, receipt_id=first.receipt_id)


def test_rejects_cross_session_id_and_title_rebinding(tmp_path):
    store, _, _ = _store(tmp_path)
    first = store.record("s1", "Original", {})
    with pytest.raises(PreviewReceiptError):
        store.record("s2", "Original", {}, receipt_id=first.receipt_id)
    with pytest.raises(PreviewReceiptError):
        store.record("s1", "Retitled", {}, receipt_id=first.receipt_id)
    assert store.get("s1", first.receipt_id) == first


def test_validate_current_detects_stale_and_unrelated_same_file_edits(tmp_path):
    store, _, sandbox = _store(tmp_path)
    target = sandbox / "src.py"
    target.write_bytes(b"preview")
    receipt = store.record("s", "Preview", {"src.py": (b"before", b"preview")})
    store.validate_current(receipt)
    target.write_bytes(b"unrelated later edit")
    with pytest.raises(PreviewReceiptError):
        store.validate_current(receipt)


def test_missing_file_and_deleted_file_are_exact_states(tmp_path):
    store, _, sandbox = _store(tmp_path)
    (sandbox / "new.py").write_bytes(b"new")
    receipt = store.record("s", "Preview", {"new.py": (None, b"new")})
    store.validate_current(receipt)
    (sandbox / "new.py").unlink()
    with pytest.raises(PreviewReceiptError):
        store.validate_current(receipt)


def test_noop_net_change_is_removed_from_aggregate(tmp_path):
    store, _, sandbox = _store(tmp_path)
    p = sandbox / "a.txt"
    p.write_bytes(b"one")
    first = store.record("s", "Preview", {"a.txt": (b"zero", b"one")})
    p.write_bytes(b"zero")
    continued = store.record("s", "Preview", {"a.txt": (b"one", b"zero")})
    assert continued.receipt_id == first.receipt_id
    assert continued.changes == {}


def test_mark_promoted_is_compare_and_swap_and_prevents_later_reuse(tmp_path):
    store, _, _ = _store(tmp_path)
    receipt = store.record("s", "Preview", {})
    promoted = store.mark_promoted(receipt, "a" * 40)
    assert promoted.stable_commit == "a" * 40
    with pytest.raises(PreviewReceiptError):
        store.mark_promoted(receipt, "b" * 40)
    next_receipt = store.record("s", "Another preview", {})
    assert next_receipt.receipt_id != receipt.receipt_id
    assert store.latest("s") == next_receipt


def test_snapshot_source_rejects_traversal_links_and_nonregular_files(tmp_path):
    store, _, sandbox = _store(tmp_path)
    with pytest.raises(PreviewReceiptError):
        store.snapshot_source("../outside")
    outside = tmp_path / "outside"
    outside.write_bytes(b"outside")
    try:
        (sandbox / "linked").symlink_to(outside)
    except (OSError, NotImplementedError):
        pytest.skip("symlink creation is unavailable")
    with pytest.raises(PreviewReceiptError):
        store.snapshot_source("linked")
    (sandbox / "folder").mkdir()
    with pytest.raises(PreviewReceiptError):
        store.snapshot_source("folder")


def test_record_does_not_create_adoptable_receipt_when_after_state_is_not_current(tmp_path):
    store, _, sandbox = _store(tmp_path)
    with pytest.raises(PreviewReceiptError):
        store.record("s", "Preview", {"src.py": (None, b"expected")})
    assert store.latest("s") is None
    assert not list((sandbox.parent).glob("*.tmp"))


def test_concurrent_receipt_updates_do_not_lose_distinct_sessions(tmp_path):
    store, storage, sandbox = _store(tmp_path)

    def create(index):
        return PreviewReceiptStore(storage, sandbox).record(f"s{index}", f"title {index}", {})

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        receipts = list(pool.map(create, range(12)))
    reopened = PreviewReceiptStore(storage, sandbox)
    assert len({item.receipt_id for item in receipts}) == 12
    assert {reopened.latest(f"s{i}").session_id for i in range(12)} == {f"s{i}" for i in range(12)}


def test_named_receipt_can_be_created_and_extended_with_same_id_in_one_turn(tmp_path):
    store, _, sandbox = _store(tmp_path)
    receipt_id = str(uuid.uuid4())
    first_file = sandbox / "one.py"
    first_file.write_bytes(b"one")
    first = store.record("s", "Named preview", {"one.py": (b"old", b"one")}, receipt_id=receipt_id)
    second_file = sandbox / "two.py"
    second_file.write_bytes(b"two")
    second = store.record("s", "Named preview", {"two.py": (None, b"two")}, receipt_id=receipt_id)
    assert first.receipt_id == second.receipt_id == receipt_id
    assert second.changes == {"one.py": (b"old", b"one"), "two.py": (None, b"two")}


def test_list_recent_is_session_scoped_latest_first_and_bounded_by_default(tmp_path):
    store, _, _ = _store(tmp_path)
    old = store.record("s", "Old", {}, receipt_id=str(uuid.uuid4()))
    new = store.record("s", "New", {}, receipt_id=str(uuid.uuid4()))
    store.record("other", "Other", {}, receipt_id=str(uuid.uuid4()))
    assert store.list_recent("s") == (new, old)
    assert store.latest("s") == new


def test_followup_revalidates_every_existing_receipt_path(tmp_path):
    store, _, sandbox = _store(tmp_path)
    first_file = sandbox / "first.py"
    first_file.write_bytes(b"first preview")
    first = store.record("s", "Preview", {"first.py": (b"original", b"first preview")})
    first_file.write_bytes(b"manual edit")

    with pytest.raises(PreviewReceiptError):
        store.validate_current(first)


def test_receipt_windows_metadata_uses_nonzero_legacy_file_identity(monkeypatch):
    import ctypes
    import self_evolution_manifest as manifest
    from self_evolution_preview_receipts import _ReceiptWindowsMetadataProvider

    class FakeFunction:
        def __init__(self, fn):
            self.fn = fn
        def __call__(self, *args):
            return self.fn(*args)

    serial = [0x12345678]

    class FakeKernel:
        def __init__(self):
            def get_info(handle, output):
                info = output._obj
                info.VolumeSerialNumber = serial[0]
                info.FileIndexHigh = 0x10203040
                info.FileIndexLow = 0x50607080
                info.FileAttributes = 0x20
                info.NumberOfLinks = 1
                return 1
            self.GetFileInformationByHandle = FakeFunction(get_info)

    monkeypatch.setattr(ctypes, "WinDLL", lambda *args, **kwargs: FakeKernel(), raising=False)
    provider = _ReceiptWindowsMetadataProvider()
    provider._filesystem_name = "exFAT"
    provider._validated_volume_serial = 0x12345678

    identity = provider.identity(123)

    assert identity == (0x12345678, (0x1020304050607080).to_bytes(16, "little"))
    assert manifest._windows_handle_identity(123, metadata_provider=provider) == identity


def test_receipt_windows_metadata_rejects_zero_file_id_except_volume_anchor(monkeypatch):
    import ctypes
    from self_evolution_preview_receipts import _ReceiptWindowsMetadataProvider

    serial = [0x12345678]

    class FakeFunction:
        def __init__(self, fn):
            self.fn = fn
        def __call__(self, *args):
            return self.fn(*args)

    class FakeKernel:
        def __init__(self):
            def get_info(handle, output):
                info = output._obj
                info.VolumeSerialNumber = serial[0]
                info.FileIndexHigh = 0
                info.FileIndexLow = 0
                info.FileAttributes = 0x10
                info.NumberOfLinks = 1
                return 1
            self.GetFileInformationByHandle = FakeFunction(get_info)

    monkeypatch.setattr(ctypes, "WinDLL", lambda *args, **kwargs: FakeKernel(), raising=False)
    provider = _ReceiptWindowsMetadataProvider()
    provider._filesystem_name = "exFAT"
    provider._validated_volume_serial = 0x12345678

    with pytest.raises(PreviewReceiptError, match="file identity is unreliable"):
        provider.identity(123)
    assert provider.identity(123, volume_anchor=True) == (0x12345678, bytes(16))
    serial[0] = 0
    with pytest.raises(PreviewReceiptError, match="file identity is unreliable"):
        provider.identity(123, volume_anchor=True)


def test_receipt_metadata_compatibility_is_enabled_only_for_positive_exfat_probe(monkeypatch):
    import ctypes
    from self_evolution_preview_receipts import _ReceiptWindowsMetadataProvider

    filesystem = ["NTFS"]

    class FakeFunction:
        def __init__(self, fn):
            self.fn = fn
        def __call__(self, *args):
            return self.fn(*args)

    class FakeKernel:
        def __init__(self):
            def volume_info(*args):
                args[6].value = filesystem[0]
                return 1
            self.GetVolumeInformationW = FakeFunction(volume_info)

    monkeypatch.setattr(ctypes, "WinDLL", lambda *args, **kwargs: FakeKernel(), raising=False)
    provider = _ReceiptWindowsMetadataProvider()

    assert not provider.legacy_compatible
    provider.configure_for_validated_volume("12345678-1234-1234-1234-123456789abc")
    assert not provider.legacy_compatible
    filesystem[0] = "exFAT"
    provider.configure_for_validated_volume("12345678-1234-1234-1234-123456789abc")
    assert provider.legacy_compatible


def test_non_exfat_receipt_handle_metadata_keeps_strict_identity_call_arity(monkeypatch):
    import ctypes
    import self_evolution_manifest as manifest

    class FakeFunction:
        def __init__(self, fn):
            self.fn = fn
        def __call__(self, *args):
            return self.fn(*args)

    class FakeKernel:
        def __init__(self):
            def query(handle, info_class, output, size):
                info = output._obj
                if info_class == 0:
                    info.LastWriteTime = 10
                    info.ChangeTime = 11
                    info.FileAttributes = 0x20
                elif info_class == 1:
                    info.EndOfFile = 3
                    info.NumberOfLinks = 1
                    info.DeletePending = False
                    info.Directory = False
                else:
                    return 0
                return 1
            self.GetFileInformationByHandleEx = FakeFunction(query)

    class StrictOnlyProvider:
        legacy_compatible = False
        def identity(self, *args, **kwargs):
            raise AssertionError("non-exFAT must not call the compatibility identity")

    monkeypatch.setattr(ctypes, "WinDLL", lambda *args, **kwargs: FakeKernel(), raising=False)
    observed = []
    strict_result = [(7, b"strict-id")]
    def strict_identity(handle):
        observed.append((handle,))
        return strict_result[0]
    monkeypatch.setattr(manifest, "_windows_handle_identity", strict_identity)

    identity, info = manifest._windows_handle_info(456, metadata_provider=StrictOnlyProvider())

    assert identity == (7, b"strict-id")
    assert observed == [(456,)]
    assert info["size"] == 3
    strict_result[0] = (7, bytes(16))
    with pytest.raises(manifest.ManifestError, match="windows_handle_identity_unavailable"):
        manifest._windows_handle_info(456, metadata_provider=StrictOnlyProvider())
    assert observed == [(456,), (456,)]
    assert manifest._windows_handle_info(456, metadata_provider=StrictOnlyProvider(),
                                          volume_anchor=True)[0] == (7, bytes(16))
