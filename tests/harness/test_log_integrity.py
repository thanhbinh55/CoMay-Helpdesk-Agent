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


@pytest.mark.parametrize(
    "change", [{"data": None}, {"type": []}, {"type": "user.message", "data": {}}, {"turn": -1}]
)
def test_invalid_payload_does_not_block_listing_healthy_threads(tmp_path, change):
    import json

    store = SessionStore(tmp_path)
    for key in ("good", "bad"):
        store.open(key).start_turn("x")
    f = store.path("bad")
    header, row = f.read_text().splitlines()
    f.write_text(header + "\n" + json.dumps({**json.loads(row), **change}) + "\n")
    with pytest.raises(SessionError):
        store.load("bad")
    assert [s.thread_id for s in store.list()] == ["good"]


def test_partial_recovery_never_truncates_newer_data(tmp_path, monkeypatch):
    from pathlib import Path

    store = SessionStore(tmp_path)
    store.open("T1").start_turn("x")
    path = store.path("T1")
    original = path.read_bytes()
    read = Path.read_bytes

    def racing_reader(file):
        content = read(file)
        with file.open("ab") as stream:
            stream.write(b"concurrent append")
        return content + b"{"

    monkeypatch.setattr(Path, "read_bytes", racing_reader)
    with pytest.raises(SessionError):
        store.load("T1")
    assert read(path) == original + b"concurrent append"


def test_masked_ids_remain_distinct_when_checked_after_restart(tmp_path):
    store = SessionStore(tmp_path)
    original = "20261218-013024-5c89"
    store.open(original).start_turn("x")
    assert store.load(original).turn == 1
    other = "20261218-013025-5c89"
    store.path(other).write_bytes(store.path(original).read_bytes())
    with pytest.raises(SessionError):
        store.load(other)
