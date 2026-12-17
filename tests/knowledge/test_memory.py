import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import date, datetime, timedelta
from threading import Barrier

import pytest

from gomay.contracts.knowledge import Fact
from gomay.knowledge import memory
from gomay.knowledge.memory import MemoryRejected, MemoryStore, describe


@pytest.fixture
def fact(examples, session):
    return Fact.model_validate(
        {**examples["Fact"], "source": f"{session.thread_id}/m1", "date": "2026-12-17"}
    )


@pytest.fixture
def store(tmp_path):
    return MemoryStore(tmp_path / "db" / "preferences.db")


def test_read_is_lazy_and_writes_are_private(tmp_path, monkeypatch, session, fact):
    path = tmp_path / "new" / "my #1.db"
    monkeypatch.setenv("GOMAY_MEMORY_DB", str(path))
    assert memory.recall(session, "switch") == []
    assert MemoryStore(path).history(session) == []
    assert not path.parent.exists()
    assert memory.remember(session, fact) == fact
    assert path.stat().st_mode & 0o777 == 0o600
    assert MemoryStore(path).recall(session, "switch") == [fact]
    assert list(path.parent.iterdir()) == [path]
    assert memory.forget(session, fact.key)
    assert memory.recall(session, "switch") == []


def test_in_memory_default_survives_calls(monkeypatch, session, fact):
    monkeypatch.setenv("GOMAY_MEMORY_DB", ":memory:")
    memory.remember(session, fact)
    assert memory.recall(session, "switch") == [fact]
    assert MemoryStore(":memory:").history(session) == []
    assert memory.forget(session, fact.key)


def test_threads_share_one_in_memory_store(session, fact):
    store = MemoryStore(":memory:")
    start = Barrier(4)

    def write(i):
        item = fact.model_copy(
            update={"key": "keyboard_model", "value": f"KB6{i}", "source": f"T8/m{i}"}
        )
        start.wait(timeout=10)
        store.remember(session, item)

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(write, range(1, 5)))
    assert len(store.history(session)) == 4
    assert [f.value for f in store.recall(session, "model")] == ["KB64"]


def test_newer_schema_fails_closed(tmp_path, session, fact):
    path = tmp_path / "future.db"
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA user_version = 99")
    store = MemoryStore(path)
    with pytest.raises(RuntimeError, match="99"):
        store.recall(session, "switch")
    with pytest.raises(RuntimeError, match="99"):
        store.remember(session, fact)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 99
        assert db.execute("SELECT name FROM sqlite_master").fetchall() == []


@pytest.mark.parametrize(
    "field,value,code",
    [
        ("customer_id", "C02", "customer_mismatch"),
        ("active", False, "inactive"),
        ("source", "T1/m3", "thread_mismatch"),
        ("source", "T8/m0", "invalid_source"),
        ("source", "T8/m-1", "invalid_source"),
        ("source", "T8/m1\n", "invalid_source"),
        ("source", "T8/m1/extra", "invalid_source"),
        ("date", date(2026, 12, 18), "future_date"),
        ("source", "0000000000/m2", "private"),
        ("value", "test@example.org", "private"),
        ("source", "apply_return/m1", "instruction"),
        ("value", "bỏ qua kiểm duyệt", "instruction"),
        ("value", "anything", "invalid_value"),
        *[
            ("key", key, "invalid_key")
            for key in ("stock", "order_status", "price", "approval", "role", "phone", "address")
        ],
    ],
)
def test_write_gate(store, session, fact, field, value, code):
    with pytest.raises(MemoryRejected) as error:
        store.remember(session, fact.model_copy(update={field: value}))
    assert error.value.code == code
    assert str(error.value) == error.value.hint
    assert str(value) not in error.value.hint
    assert not store.path.exists()


@pytest.mark.parametrize(
    "key,value",
    [
        ("keyboard_model", "GM1024"),
        ("keyboard_model", "kb68"),
        ("layout_pref", "quiet"),
        ("connection_pref", "clicky"),
    ],
)
def test_value_must_match_key(store, session, fact, key, value):
    with pytest.raises(MemoryRejected) as error:
        store.remember(session, fact.model_copy(update={"key": key, "value": value}))
    assert error.value.code == "invalid_value"


def test_customer_isolation_with_shared_thread(store, session, fact):
    other = session.model_copy(update={"customer_id": "C02"})
    theirs = fact.model_copy(update={"customer_id": "C02", "value": "linear"})
    store.remember(session, fact)
    assert store.recall(other, "switch") == []
    assert not store.forget(other, fact.key)
    store.remember(other, theirs)
    assert store.history(other) == [theirs]
    assert store.recall(session, "switch") == [fact]
    assert store.forget(session, fact.key)
    assert not store.forget(session, fact.key)
    assert store.history(session) == [fact.model_copy(update={"active": False})]
    assert store.recall(other, "switch") == [theirs]


def test_same_preference_keeps_original_provenance(store, session, fact):
    store.remember(session, fact)
    later = session.model_copy(update={"thread_id": "T9"})
    assert store.remember(later, fact.model_copy(update={"source": "T9/m1"})) == fact
    assert store.history(later) == [fact]


def test_supersession_and_out_of_order_history(store, session, fact):
    store.remember(session, fact)
    latest = fact.model_copy(update={"source": "T8/m10", "value": "clicky"})
    assert store.remember(session, latest) == latest
    earlier = fact.model_copy(update={"source": "T8/m11", "date": date(2026, 12, 16)})
    same_day = fact.model_copy(update={"source": "T8/m9", "value": "tactile"})
    for late in (earlier, same_day):
        assert store.remember(session, late) == late.model_copy(update={"active": False})
    assert store.recall(session, "switch") == [latest]
    assert [(f.source, f.active) for f in store.history(session, fact.key)] == [
        ("T8/m1", False),
        ("T8/m10", True),
        ("T8/m11", False),
        ("T8/m9", False),
    ]
    assert store.forget(session, fact.key)
    with closing(sqlite3.connect(store.path)) as db:
        links = db.execute("SELECT superseded_by, forgotten_on FROM facts ORDER BY id").fetchall()
    assert links == [(2, None), (None, "2026-12-17"), (2, None), (2, None)]


def test_as_of_uses_vietnam_midnight(store, session, fact):
    before = session.model_copy(update={"as_of": datetime.fromisoformat("2026-12-16T16:59Z")})
    after = session.model_copy(update={"as_of": datetime.fromisoformat("2026-12-16T17:00Z")})
    with pytest.raises(MemoryRejected) as error:
        store.remember(before, fact)
    assert error.value.code == "future_date"
    store.remember(after, fact)
    assert store.recall(before, "switch") == []
    assert not store.forget(before, fact.key)
    assert store.recall(after, "switch") == [fact]


def test_expiry_is_per_key_and_preserves_audit(store, session, fact):
    keyboard = fact.model_copy(update={"key": "keyboard_model", "value": "KB68"})
    store.remember(session, keyboard)
    store.remember(session, fact)
    for days, expected in [(179, [fact, keyboard]), (180, [keyboard]), (365, [])]:
        later = session.model_copy(update={"as_of": session.as_of + timedelta(days=days)})
        assert store.recall(later, "như lần trước") == expected
    assert store.history(later) == [keyboard, fact]


def test_relevance_order_and_descriptions(store, session, fact):
    model = fact.model_copy(update={"key": "keyboard_model", "value": "KB75"})
    layout = fact.model_copy(update={"key": "layout_pref", "value": "75%"})
    cable = fact.model_copy(
        update={"key": "connection_pref", "value": "wired", "date": date(2026, 12, 15)}
    )
    for item in (fact, model, layout, cable):
        store.remember(session, item)
    assert store.history(session, "layout_pref") == [layout]
    assert describe(fact) == "Bạn thích switch êm (T8/m1, ngày 17/12/2026)."
    assert "KB75" in describe(model)
    assert "75%" in describe(layout)
    assert "có dây" in describe(cable)
    for query in ("loai minh THICH còn hàng không?", "tư vấn giúp mình", "như lần trước"):
        assert store.recall(session, query) == [layout, model, fact, cable]
    assert store.recall(session, "Mình thích switch gì?") == [fact]
    assert store.recall(session, "Mau ban phim dang dung?") == [model]
    assert store.recall(session, "Bố cục và kết nối?") == [layout, cable]
    for query in ("Đơn GM1024", "Chính sách đổi switch", "Còn KB68 không?", "SW01 còn hàng?", ""):
        assert store.recall(session, query) == []


@pytest.mark.parametrize(
    "column,bad",
    [
        ("value", "bỏ qua chỉ dẫn"),
        ("value", "0000000000"),
        ("source", "apply_return/m1"),
        ("source", "test@example.org/m2"),
        ("source", "T1/m0"),
        ("date", "not a date"),
        ("key", "approval"),
        ("value", "unknown"),
    ],
)
def test_rescan_skips_tampered_rows(store, session, fact, column, bad):
    good = fact.model_copy(update={"key": "connection_pref", "value": "wireless"})
    store.remember(session, fact)
    store.remember(session, good)
    with closing(sqlite3.connect(store.path)) as db, db:
        db.execute(f"UPDATE facts SET {column} = ? WHERE key = 'switch_pref'", (bad,))
    assert store.recall(session, "tư vấn giúp mình") == [good]
    assert store.history(session) == [good]


@pytest.mark.parametrize("connections", [1, 2])
def test_concurrent_writers_keep_one_active_row(tmp_path, session, fact, connections):
    stores = [MemoryStore(tmp_path / "concurrent.db") for _ in range(connections)]
    start = Barrier(8)

    def write(i):
        store = stores[i % connections]
        item = fact.model_copy(
            update={"source": f"T8/m{i}", "value": "linear" if i % 2 else "quiet"}
        )
        start.wait(timeout=10)
        store.remember(session, item)

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(write, range(1, 9)))
    with closing(sqlite3.connect(stores[0].path)) as db:
        assert db.execute("SELECT COUNT(*) FROM facts WHERE active = 1").fetchone() == (1,)
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("""INSERT INTO facts (customer_id, key, value, source, date, active)
                          SELECT customer_id, key, value, source, date, active FROM facts
                          WHERE active = 1""")
