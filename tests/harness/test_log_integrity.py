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


def test_copy_cannot_be_opened_as_another_customers_conversation(tmp_path):
    store = SessionStore(tmp_path)
    store.open("C01.T1").start_turn("Dữ liệu riêng")
    store.path("C02.T1").write_bytes(store.path("C01.T1").read_bytes())
    with pytest.raises(SessionError, match="không khớp"):
        store.load("C02.T1")
    assert [s.thread_id for s in store.list()] == ["C01.T1"]
