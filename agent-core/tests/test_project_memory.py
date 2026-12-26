import hashlib
from chat_workspace import resolve_turn_files, save_receipts
from host_scope import HostRoot, HostScopeConfig
from project_memory import (
    project_context,
    remember_explicit,
    remember_directory,
    remember_receipts,
)
from session import create_new
from tests.isolation_helpers import temporary_agent_paths


def bind(session, project_id="alpha"):
    root = session.paths.workspace / project_id
    root.mkdir(parents=True, exist_ok=True)
    session.meta.project_id = project_id
    session.meta.project_root = f"workspace/{project_id}"
    session.meta.active_shell = "project"
    return root


def test_project_memory_cross_session_and_explicit_notes():
    with temporary_agent_paths() as paths:
        s1 = create_new(paths, conversation_id="_project_memory_a")
        root = bind(s1)
        media = paths.workspace / "media"
        media.mkdir()
        config = HostScopeConfig()
        assert remember_directory(s1, config, media)
        assert remember_explicit(s1, config, kind="decision", text="采用方案B")
        s2 = create_new(paths, conversation_id="_project_memory_b")
        bind(s2)
        context = project_context(s2, config)
        assert context["directories"] == [
            {"ref": "workspace/media", "root": str(media)}
        ]
        assert context["entries"][0]["text"] == "采用方案B"
        assert (
            project_context(create_new(paths, conversation_id="_ordinary"), config)
            == {}
        )


def test_receipts_use_sent_sha_and_context_never_reads_material(monkeypatch):
    with temporary_agent_paths() as paths:
        session = create_new(paths, conversation_id="_project_memory_receipt")
        bind(session)
        media = paths.workspace / "media"
        media.mkdir()
        sent_digest = hashlib.sha256(b"bytes sent").hexdigest()
        request = {
            "directory_root": media,
            "receipts": [
                {
                    "path": "ok.png",
                    "status": "responded",
                    "model": "vision",
                    "sha256": sent_digest,
                },
                {"path": "failed.png", "status": "failed", "model": "vision"},
                {"path": "pending.png", "status": "unattempted", "model": ""},
            ],
        }
        remember_receipts(session, HostScopeConfig(), request)

        def forbidden(*args, **kwargs):
            raise AssertionError("project context must not read material bytes")

        monkeypatch.setattr(type(media / "ok.png"), "read_bytes", forbidden)
        rows = project_context(session, HostScopeConfig())["receipts"]
        assert len(rows) == 1 and rows[0]["sha256"] == sent_digest
        assert rows[0]["directory_root"] == str(media)


def test_revocation_version_change_and_explicit_clear():
    with temporary_agent_paths() as paths:
        session = create_new(paths, conversation_id="_project_memory_invalidation")
        root = bind(session)
        config = HostScopeConfig()
        media = paths.workspace / "media"
        media.mkdir()
        assert remember_directory(session, config, media)
        assert project_context(session, config)["directories"]
        (root / "PROJECT.md").write_text("version one", encoding="utf-8")
        assert project_context(session, config)["directories"] == []
        assert remember_directory(session, config, media)
        session.meta.active_shell = "grow"
        assert project_context(session, config) == {}


def test_resolve_turn_files_wires_explicit_project_notes():
    with temporary_agent_paths() as paths:
        session = create_new(paths, conversation_id="_project_memory_wire")
        bind(session)
        resolve_turn_files(
            "项目决定：本轮只改接口",
            session=session,
            config=HostScopeConfig(),
            existing_items=[],
        )
        resolve_turn_files(
            "项目进度：接口已完成",
            session=session,
            config=HostScopeConfig(),
            existing_items=[],
        )
        entries = project_context(session, HostScopeConfig())["entries"]
        assert [entry["kind"] for entry in entries] == ["decision", "progress"]


def test_file_level_deny_invalidates_receipt_without_opening_content(tmp_path):
    with temporary_agent_paths() as paths:
        session = create_new(paths, conversation_id="_project_memory_file_deny")
        bind(session)
        external = tmp_path / "materials"
        external.mkdir()
        config = HostScopeConfig(
            host_roots=[
                HostRoot(
                    id="materials",
                    path=tmp_path,
                    label="Materials",
                    added_at="2026-01-01T00:00:00Z",
                    read=True,
                    write=False,
                )
            ],
            deny_globs=["**/blocked.png"],
        )
        digest = hashlib.sha256(b"sent").hexdigest()
        remember_receipts(
            session,
            config,
            {
                "directory_root": external,
                "receipts": [
                    {"path": "blocked.png", "status": "responded", "sha256": digest},
                ],
            },
        )
        assert project_context(session, config)["receipts"] == []


def test_workspace_clear_blocks_project_fallback():
    with temporary_agent_paths() as paths:
        session = create_new(paths, conversation_id="_project_memory_clear")
        bind(session)
        media = paths.workspace / "media"
        media.mkdir()
        assert remember_directory(session, HostScopeConfig(), media)
        resolve_turn_files(
            "解除目录绑定", session=session, config=HostScopeConfig(), existing_items=[]
        )
        result, note = resolve_turn_files(
            "看看第一集", session=session, config=HostScopeConfig(), existing_items=[]
        )
        assert not result.selection
        assert not note


def test_turn_recall_rejects_changed_image_and_restores_explicit_notes():
    with temporary_agent_paths() as paths:
        a = create_new(paths, conversation_id="_recall_a")
        root = bind(a) / "pages"
        root.mkdir()
        image = root / "1.png"
        image.write_bytes(b"a")

        def turn(s, text):
            return resolve_turn_files(
                text, session=s, config=HostScopeConfig(), existing_items=[]
            )

        turn(a, str(root))
        turn(a, "项目决定：采用方案B")
        save_receipts(
            a,
            {
                "directory_root": root,
                "receipts": [
                    {
                        "path": "1.png",
                        "status": "responded",
                        "sha256": hashlib.sha256(b"a").hexdigest(),
                    }
                ],
            },
        )
        b = create_new(paths, conversation_id="_recall_b")
        bind(b)
        assert "采用方案B" in turn(b, "继续上次的项目")[1]
        assert "1.png" in turn(b, "看过哪些图片")[1]
        image.write_bytes(b"b")
        assert "文件已变化" in turn(b, "看过哪些图片")[1]
