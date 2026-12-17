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
