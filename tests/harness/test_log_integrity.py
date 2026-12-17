import pytest

from gomay.harness.session import SessionError, SessionStore


def test_linked_thread_cannot_read_or_repair_another_file(tmp_path):
    target = tmp_path / "sensitive"
    target.write_bytes(b"incomplete")
    store = SessionStore(tmp_path)
    store.path("T1").symlink_to(target)
    with pytest.raises(SessionError):
        store.open("T1")
    assert not store.list()
    assert target.read_bytes() == b"incomplete"
