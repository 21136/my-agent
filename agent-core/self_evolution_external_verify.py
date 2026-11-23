"""Host-owned compile gate for an external Python candidate, not a test runner for it."""
from __future__ import annotations

import io
import re
import tarfile
from collections.abc import Callable, Mapping

from self_evolution_auto_runner import DockerVerifier, Verification


_IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}")
_TEST = "agent-core/tests/test_host_handoff_compile.py"


def _compile_projection(files: Mapping[str, bytes]) -> tuple[bytes, tuple[str, ...]]:
    # Even filenames from the candidate are data. Nothing lands on an import or
    # pytest collection path; the only Python the container runs is host-owned.
    rows = [
        (f"agent-core/_handoff_payload/{i:03}.py", name, files[name])
        for i, name in enumerate(sorted(files))
    ]
    table = tuple((member.removeprefix("agent-core/"), name) for member, name, _ in rows)
    guard = (
        "from pathlib import Path\n"
        "\n"
        "def test_compile_all_files():\n"
        f"    files = {table!r}\n"
        "    assert files\n"
        "    root = Path(__file__).resolve().parents[1]\n"
        "    for payload, name in files:\n"
        "        try:\n"
        "            compile((root / payload).read_bytes(), name, 'exec', dont_inherit=True)\n"
        "        except SyntaxError as error:\n"
        "            raise AssertionError(f'{name}:{error.lineno}: invalid Python source') from None\n"
    ).encode("utf-8")
    members = ((_TEST, guard), *((member, data) for member, _, data in rows))
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w", format=tarfile.USTAR_FORMAT) as archive:
        for path, data in members:
            info = tarfile.TarInfo(path)
            info.size, info.mode = len(data), 0o644
            archive.addfile(info, io.BytesIO(data))
    return stream.getvalue(), tuple(path for path, _ in members)


def verify_external_projection(
    image: str,
    baseline: Mapping[str, bytes],
    projected: Mapping[str, bytes],
    *,
    cancelled: Callable[[], bool],
) -> Verification:
    """Check the exact projected bytes with the locally pinned image; don't import them."""
    if not isinstance(image, str) or not _IMAGE_ID.fullmatch(image):
        return Verification(False, "固定检查需要宿主配置本地不可变的验证镜像。")
    if not projected or not baseline.keys() <= projected.keys():
        return Verification(False, "外部候选的文件范围无效。")
    stages = [("合入后", projected)]
    if baseline:
        stages.insert(0, ("稳定基线", baseline))
    for label, files in stages:
        if cancelled():
            return Verification(False, "外部候选检查已取消。")
        archive, paths = _compile_projection(files)
        verifier = DockerVerifier(image, (_TEST,), allowed_paths=paths, minimum_passes=1)
        result = verifier.run(archive, cancelled=cancelled)
        if not result.passed:
            return Verification(False, f"{label}隔离语法检查未通过：{result.summary}", result.return_code)
    if cancelled():
        return Verification(False, "外部候选检查已取消。")
    return Verification(True, f"隔离语法检查通过（{len(projected)} 个合入后文件；未运行候选代码或业务测试）。", 0)
