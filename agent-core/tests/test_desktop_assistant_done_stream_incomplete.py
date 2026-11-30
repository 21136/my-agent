"""Desktop assistant.done must carry stream_incomplete when the repl emitted an empty terminal."""

from __future__ import annotations

from paths import AgentPaths
from server import WsBridge, _repl_assistant_output_fn
from session import create_new


def test_repl_assistant_output_forwards_stream_incomplete_finish_reason():
    paths = AgentPaths.discover()
    session = create_new(paths)
    session.save()
    events: list[dict] = []
    bridge = WsBridge(emit=events.append, paths=paths)
    bridge.begin_turn()
    from main import ConversationRepl

    repl = ConversationRepl.from_session(
        session,
        paths=paths,
        input_fn=lambda _prompt: "",
        output_fn=lambda _text: None,
    )
    repl.last_turn_finish_reason = "stream_incomplete"
    repl.assistant_output_fn = _repl_assistant_output_fn(bridge, repl)
    repl.assistant_output_fn("")

    assistant_done = [event for event in events if event.get("type") == "assistant.done"]
    assert len(assistant_done) == 1
    assert assistant_done[0]["text"] == ""
    assert assistant_done[0]["finish_reason"] == "stream_incomplete"


def test_repl_assistant_output_omits_finish_reason_for_completed_turn():
    paths = AgentPaths.discover()
    session = create_new(paths)
    session.save()
    events: list[dict] = []
    bridge = WsBridge(emit=events.append, paths=paths)
    bridge.begin_turn()
    from main import ConversationRepl

    repl = ConversationRepl.from_session(
        session,
        paths=paths,
        input_fn=lambda _prompt: "",
        output_fn=lambda _text: None,
    )
    repl.last_turn_finish_reason = "completed"
    repl.assistant_output_fn = _repl_assistant_output_fn(bridge, repl)
    repl.assistant_output_fn("done text")

    assistant_done = [event for event in events if event.get("type") == "assistant.done"]
    assert len(assistant_done) == 1
    assert assistant_done[0]["text"] == "done text"
    assert "finish_reason" not in assistant_done[0]