"""Hermes-style double scanning and DeepSeek-style history, with Agents SDK SQLite locking.

Preferences are historical context only. Always look up live shop data separately.
"""

import os
import re
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import closing, contextmanager, nullcontext
from datetime import date, timedelta, timezone
from functools import lru_cache
from pathlib import Path

from gomay.contracts.agent import Session
from gomay.contracts.knowledge import Fact

from . import safety
from .text import find_skus, normalise

_DEFAULT_PATH = Path(__file__).resolve().parents[3] / ".local" / "memory.db"
_VERSION = 1
_LOCAL_TIME = timezone(timedelta(hours=7))
_SOURCE = re.compile(r"([\w.:-]{1,128})/m([1-9][0-9]{0,18})")

# Four slots bound the active profile. Expiry affects recall, never the audit trail.
_TTL_DAYS = {"switch_pref": 180, "keyboard_model": 365, "layout_pref": 180, "connection_pref": 180}
_LABELS = {
    "switch_pref": {
        "quiet": "switch êm",
        "clicky": "switch có tiếng",
        "linear": "switch tuyến tính",
        "tactile": "switch có khấc",
    },
    "layout_pref": {
        "60%": "bố cục 60%",
        "65%": "bố cục 65%",
        "68%": "bố cục 68%",
        "75%": "bố cục 75%",
        "80%": "bố cục 80%",
        "96%": "bố cục 96%",
        "100%": "bố cục đầy đủ",
        "tkl": "bố cục không có cụm phím số",
        "fullsize": "bố cục đầy đủ",
        "ansi": "bố cục ANSI",
        "iso": "bố cục ISO",
    },
    "connection_pref": {"wired": "kết nối có dây", "wireless": "kết nối không dây"},
}


class MemoryRejected(ValueError):
    def __init__(self, code: str, hint: str):
        self.code = code
        self.hint = hint
        super().__init__(hint)


def _today(session: Session) -> date:
    return session.as_of.astimezone(_LOCAL_TIME).date()


def _check_content(fact: Fact) -> None:
    for text in (fact.value, fact.source):
        if safety.find_private(text):
            raise MemoryRejected("private", "Không lưu dữ liệu riêng tư.")
        if safety.find_instruction(text):
            raise MemoryRejected("instruction", "Không lưu chỉ thị cho trợ lý.")
    if not _SOURCE.fullmatch(fact.source):
        raise MemoryRejected("invalid_source", "Nguồn phải có mã phiên và số tin nhắn hợp lệ.")
    if fact.key not in _TTL_DAYS:
        raise MemoryRejected("invalid_key", "Chỉ lưu sở thích về bàn phím.")
    if fact.key == "keyboard_model":
        valid = re.fullmatch("[A-Z]{2}[0-9]{2}", fact.value)
    else:
        valid = fact.value in _LABELS[fact.key]
    if not valid:
        raise MemoryRejected("invalid_value", "Giá trị không hợp lệ cho sở thích này.")


def _check_write(session: Session, fact: Fact) -> None:
    if fact.customer_id != session.customer_id:
        raise MemoryRejected("customer_mismatch", "Dữ kiện không thuộc khách hàng hiện tại.")
    if not fact.active:
        raise MemoryRejected("inactive", "Chỉ ghi nhận dữ kiện đang có hiệu lực.")
    if fact.date > _today(session):
        raise MemoryRejected("future_date", "Ngày ghi nhận không được ở tương lai.")
    _check_content(fact)
    if fact.source.partition("/")[0] != session.thread_id:
        raise MemoryRejected("thread_mismatch", "Nguồn không thuộc phiên hiện tại.")


def describe(fact: Fact) -> str:
    _check_content(fact)
    if fact.key == "keyboard_model":
        label = f"Bạn dùng bàn phím {fact.value}"
    else:
        label = f"Bạn thích {_LABELS[fact.key][fact.value]}"
    return f"{label} ({fact.source}, ngày {fact.date:%d/%m/%Y})."


_TOPICS = {
    "switch_pref": r"switch|cong tac|clicky|linear|tactile|tieng go|do on|go em",
    "keyboard_model": r"model|mau ban phim|ban phim (?:gi|nao)|dang dung (?:mau|loai) nao|ma may",
    "layout_pref": r"layout|bo cuc|kich thuoc|tkl|full ?size|ansi|iso",
    "connection_pref": r"ket noi|(?:co|khong) day|bluetooth|wired|wireless",
}


def _relevant(query: str) -> set[str]:
    text = normalise(query)
    personal = re.search(r"\b(thich|uu tien|thuong dung|dang dung|nhu lan truoc)\b", text)
    if not personal and (
        find_skus(query)
        or re.search(
            r"\b(don hang|ma don|gm[0-9]+|ton kho|con hang|het hang|gia bao nhieu|chinh sach|"
            r"bao hanh|doi tra|doi hang|hoan tien|van chuyen|giao hang)\b",
            text,
        )
    ):
        return set()
    topics = {k for k, pattern in _TOPICS.items() if re.search(rf"\b({pattern})\b", text)}
    if topics:
        return topics
    if re.search(
        r"\b(so thich|gu cua minh|loai (?:minh|toi|em) thich|thich gi|tu van|"
        r"nhu lan truoc|nho gi|da luu gi|goi y giup)\b",
        text,
    ):
        return set(_TTL_DAYS)
    return set()


def _decode(row: sqlite3.Row) -> Fact | None:
    try:
        fact = Fact(
            customer_id=row["customer_id"],
            key=row["key"],
            value=row["value"],
            source=row["source"],
            date=date.fromisoformat(row["date"]),
            active=row["active"] == 1,
        )
        _check_content(fact)
        return fact
    except (TypeError, ValueError):
        # A malformed or tampered row must not enter the prompt or mask other rows.
        return None


def _fresh(fact: Fact, today: date) -> bool:
    return 0 <= (today - fact.date).days < _TTL_DAYS[fact.key]


def _older(fact: Fact, current: Fact) -> bool:
    if fact.date != current.date:
        return fact.date < current.date
    # Message numbers are comparable only within a thread. Otherwise use arrival order.
    thread, number = fact.source.rsplit("/m", 1)
    other_thread, other_number = current.source.rsplit("/m", 1)
    return thread == other_thread and int(number) < int(other_number)


def _schema(db: sqlite3.Connection) -> None:
    db.execute("""
        CREATE TABLE facts (
            id INTEGER PRIMARY KEY,
            customer_id TEXT NOT NULL,
            key TEXT NOT NULL,
            value TEXT NOT NULL,
            source TEXT NOT NULL,
            date TEXT NOT NULL,
            active INTEGER NOT NULL CHECK (active IN (0, 1)),
            superseded_by INTEGER REFERENCES facts(id),
            forgotten_on TEXT
        )
    """)
    db.execute("CREATE UNIQUE INDEX active_fact ON facts(customer_id, key) WHERE active = 1")
    db.execute("CREATE INDEX customer_history ON facts(customer_id, id)")
    db.execute(f"PRAGMA user_version = {_VERSION}")


def _save(db: sqlite3.Connection, fact: Fact) -> Fact:
    row = db.execute(
        "SELECT * FROM facts WHERE customer_id = ? AND key = ? AND active = 1",
        (fact.customer_id, fact.key),
    ).fetchone()
    current = _decode(row) if row else None
    if current and current.value == fact.value and _fresh(current, fact.date):
        return current
    stale = current and _older(fact, current)
    cursor = db.execute(
        """INSERT INTO facts (customer_id, key, value, source, date, active, superseded_by)
           VALUES (?, ?, ?, ?, ?, 0, ?)""",
        (
            fact.customer_id,
            fact.key,
            fact.value,
            fact.source,
            fact.date.isoformat(),
            row["id"] if stale else None,
        ),
    )
    if stale:
        return fact.model_copy(update={"active": False})
    if row:
        db.execute(
            "UPDATE facts SET active = 0, superseded_by = ? WHERE id = ?",
            (cursor.lastrowid, row["id"]),
        )
    db.execute("UPDATE facts SET active = 1 WHERE id = ?", (cursor.lastrowid,))
    return fact


def _forget(db: sqlite3.Connection, session: Session, key: str) -> bool:
    today = _today(session).isoformat()
    cursor = db.execute(
        """UPDATE facts SET active = 0, forgotten_on = ?
           WHERE customer_id = ? AND key = ? AND active = 1 AND date <= ?""",
        (today, session.customer_id, key, today),
    )
    return cursor.rowcount == 1


class MemoryStore:
    """Keep each file transaction independent. Only :memory: needs a shared connection."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self._lock = threading.Lock()
        self._memory = (
            sqlite3.connect(":memory:", check_same_thread=False)
            if str(path) == ":memory:"
            else None
        )

    @contextmanager
    def _connection(self, *, write: bool = False) -> Iterator[sqlite3.Connection | None]:
        if self._memory is not None:
            connection = nullcontext(self._memory)
        else:
            if write:
                self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                try:
                    self.path.touch(mode=0o600, exist_ok=False)
                except FileExistsError:
                    pass
            elif not self.path.exists():
                yield None
                return
            # Use the rollback journal. Even mode=ro can create WAL sidecars.
            uri = self.path.absolute().as_uri() + ("?mode=rw" if write else "?mode=ro")
            connection = closing(sqlite3.connect(uri, uri=True, timeout=10))

        with self._lock, connection as db, db:
            db.row_factory = sqlite3.Row
            if write:
                db.execute("BEGIN IMMEDIATE")
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version == 0 and write:
                _schema(db)
            elif version not in (0, _VERSION):
                raise RuntimeError(
                    f"Phiên bản bộ nhớ {version} không được hỗ trợ (cần {_VERSION})."
                )
            yield db if write or version else None

    def remember(self, session: Session, fact: Fact) -> Fact:
        _check_write(session, fact)
        with self._connection(write=True) as db:
            return _save(db, fact)

    def forget(self, session: Session, key: str) -> bool:
        with self._connection(write=True) as db:
            return _forget(db, session, key)

    def history(self, session: Session, key: str | None = None) -> list[Fact]:
        """Return safe entries in append order, including expired and inactive ones."""
        with self._connection() as db:
            if db is None:
                return []
            rows = db.execute(
                """SELECT * FROM facts WHERE customer_id = ? AND (? IS NULL OR key = ?)
                   ORDER BY id""",
                (session.customer_id, key, key),
            )
            return [fact for row in rows if (fact := _decode(row))]

    def recall(self, session: Session, query: str) -> list[Fact]:
        keys = _relevant(query)
        today = _today(session)
        with self._connection() as db:
            if db is None or not keys:
                return []
            rows = db.execute(
                """SELECT * FROM facts WHERE customer_id = ? AND active = 1
                   ORDER BY date DESC, id DESC""",
                (session.customer_id,),
            )
            return [
                fact
                for row in rows
                if row["key"] in keys and (fact := _decode(row)) and _fresh(fact, today)
            ]


@lru_cache(maxsize=1)
def _store(path: str) -> MemoryStore:
    return MemoryStore(path)


def _default() -> MemoryStore:
    return _store(os.getenv("GOMAY_MEMORY_DB") or str(_DEFAULT_PATH))


def recall(session: Session, query: str) -> list[Fact]:
    return _default().recall(session, query)


def remember(session: Session, fact: Fact) -> Fact:
    return _default().remember(session, fact)


def forget(session: Session, key: str) -> bool:
    return _default().forget(session, key)
