from __future__ import annotations

import json


def test_review_document_is_strict_json_with_full_per_file_utf8_diffs():
    from self_evolution_external_handoff import (
        EXTERNAL_HANDOFF_REVIEW_PREFIX,
        _review_document,
    )

    document = _review_document(
        "a" * 40,
        "修复 timeout",
        {
            "agent-core/a.py": ("modified", b"VALUE = 1\n", b"VALUE = 2\n"),
            "agent-core/tests/test_new.py": ("added", None, "def test_新增():\n    assert True\n".encode("utf-8")),
        },
    )
    assert document.startswith(EXTERNAL_HANDOFF_REVIEW_PREFIX)
    payload = json.loads(document[len(EXTERNAL_HANDOFF_REVIEW_PREFIX):])
    assert set(payload) == {"commit", "title", "check", "files"}
    assert payload["commit"] == "a" * 40
    assert payload["title"] == "修复 timeout"
    assert payload["check"] == "isolated_syntax_only"
    assert payload["files"] == [
        {"path": "agent-core/a.py", "operation": "modified", "diff": payload["files"][0]["diff"]},
        {"path": "agent-core/tests/test_new.py", "operation": "added", "diff": payload["files"][1]["diff"]},
    ]
    assert "-VALUE = 1\n" in payload["files"][0]["diff"]
    assert "+VALUE = 2\n" in payload["files"][0]["diff"]
    assert "def test_新增" in payload["files"][1]["diff"]
    assert "..." not in "".join(item["diff"] for item in payload["files"])
