import pytest

from gomay.contracts.quality import Event
from gomay.helpdesk.events import EventSink


def event(session, channel="audit"):
    return Event(
        run_id="R1",
        seq=1,
        channel=channel,
        at=session.as_of,
        event="test",
        actor_id="shop",
        call_id=None,
        request_id=None,
        details={},
    )


@pytest.mark.parametrize("name", [".lock", "trace.jsonl", "audit.jsonl", "directory"])
def test_unsafe_event_links_are_not_followed(tmp_path, session, name):
    dest = tmp_path / "other"
    dest.mkdir()
    sensitive = dest / "private"
    sensitive.write_bytes(b"do not truncate")
    folder = tmp_path / "R1"
    if name == "directory":
        folder.symlink_to(dest, target_is_directory=True)
    else:
        folder.mkdir()
        (folder / name).symlink_to(sensitive)
    with pytest.raises(ValueError):
        EventSink(tmp_path).emit(event(session))
    assert sensitive.read_bytes() == b"do not truncate" and not (dest / "audit.jsonl").exists()


def test_audit_is_synced_before_publication_and_private_by_default(session, tmp_path, monkeypatch):
    sync = []
    sink = EventSink(tmp_path)
    monkeypatch.setattr("gomay.helpdesk.events.os.fsync", lambda fd: sync.append(len(sink.events)))
    sink.emit(event(session))
    assert sync == [0] and len(sink.events) == 1
    assert (tmp_path / "R1" / "audit.jsonl").stat().st_mode & 0o077 == 0


def test_audit_resume_refuses_cross_run_data_and_ignores_foreign_files(tmp_path, session):
    sink = EventSink(tmp_path)
    sink.emit(event(session))
    unrelated = tmp_path / "R1" / "notes.jsonl"
    unrelated.write_text("unrelated")
    sink.emit(event(session, "trace"))
    assert unrelated.read_text() == "unrelated"
    target = tmp_path / "R1" / "audit.jsonl"
    target.write_text(event(session).model_copy(update={"run_id": "R2"}).model_dump_json() + "\n")
    with pytest.raises(ValueError, match="lượt chạy"):
        sink.emit(event(session))


def test_local_and_invalid_tool_calls_have_sanitized_audit(tmp_path, session):
    from gomay.models.scripted import call, say

    from .scripts import app_at, plan

    app = app_at(
        tmp_path,
        plan(),
        call(("load_skill", {"name": "support"})),
        call(("not_a_real_tool", {"query": "test-canary"})),
        say("Chào bạn."),
    )
    try:
        app.graph.run_turn(session, "Xin chào")
        audit = [e for e in app.agent.events.events if e.event == "agent_tool"]
        assert [e.details["name"] for e in audit] == ["load_skill", "unknown"]
        assert [e.details["ok"] for e in audit] == [True, False]
        assert all(e.channel == "audit" and e.call_id for e in audit)
        assert "test-canary" not in str(audit)
    finally:
        app.close()
