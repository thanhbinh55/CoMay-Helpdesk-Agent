"""Hermes-style double scanning and DeepSeek-style history, with Agents SDK SQLite locking.

Preferences are historical context only. Always look up live shop data separately.
"""

import os
import re
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import closing, contextmanager, nullcontext
from dataclasses import dataclass, field
from datetime import date, timedelta, timezone
from functools import lru_cache
from pathlib import Path

from gomay.contracts.agent import Session
from gomay.contracts.knowledge import Fact

from . import safety
from .extract import LABELS, ModelCall, extract, topics, valid_value
from .text import find_skus, normalise

_DEFAULT_PATH = Path(__file__).resolve().parents[3] / ".local" / "memory.db"
_VERSION = 1
_LOCAL_TIME = timezone(timedelta(hours=7))
_SOURCE = re.compile(r"([\w.:-]{1,128})/m([1-9][0-9]{0,18})")

# Four slots bound the active profile. Expiry affects recall, never the audit trail.
_TTL_DAYS = {"switch_pref": 180, "keyboard_model": 365, "layout_pref": 180, "connection_pref": 180}


class MemoryRejected(ValueError):
    def __init__(self, code: str, hint: str):
        self.code = code
        self.hint = hint
        super().__init__(hint)


def _today(session: Session) -> date:
    return session.as_of.astimezone(_LOCAL_TIME).date()


def _scan(text: str) -> None:
    if safety.find_private(text):
        raise MemoryRejected("private", "Không lưu dữ liệu riêng tư.")
    if safety.find_instruction(text):
        raise MemoryRejected("instruction", "Không lưu chỉ thị cho trợ lý.")


def _check_source(source: str) -> None:
    _scan(source)
    if not _SOURCE.fullmatch(source):
        raise MemoryRejected("invalid_source", "Nguồn phải có mã phiên và số tin nhắn hợp lệ.")


def _check_content(fact: Fact) -> None:
    _check_source(fact.source)
    _scan(fact.value)
    if fact.key not in _TTL_DAYS:
        raise MemoryRejected("invalid_key", "Chỉ lưu sở thích về bàn phím.")
    if not valid_value(fact.key, fact.value):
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
        label = f"Bạn thích {LABELS[fact.key][fact.value]}"
    return f"{label} ({fact.source}, ngày {fact.date:%d/%m/%Y})."


def _relevant(query: str) -> set[str]:
    text = normalise(query)
    personal = re.search(r"\b(thich|uu tien|thuong dung|dang dung|nhu lan truoc)\b", text)
    if not personal and (
        find_skus(query)
        or re.search(
            r"\b(don hang|don cua|minh dat|ma don|gm[0-9]+|ton kho|con hang|het hang|gia bao nhieu|chinh sach|"
            r"bao hanh|doi tra|doi hang|hoan tien|van chuyen|giao hang)\b",
            text,
        )
    ):
        return set()
    if keys := topics(text):
        return keys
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


def _save(db: sqlite3.Connection, fact: Fact, *, explicit: bool) -> tuple[Fact, bool]:
    row = db.execute(
        "SELECT * FROM facts WHERE customer_id = ? AND key = ? AND active = 1",
        (fact.customer_id, fact.key),
    ).fetchone()
    current = _decode(row) if row else None
    if not explicit and (not current or not _fresh(current, fact.date)):
        raise MemoryRejected("no_consent", "Cần khách hàng cho phép lưu sở thích mới.")
    if current and current.value == fact.value and _fresh(current, fact.date):
        return current, False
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
        return fact.model_copy(update={"active": False}), True
    if row:
        db.execute(
            "UPDATE facts SET active = 0, superseded_by = ? WHERE id = ?",
            (cursor.lastrowid, row["id"]),
        )
    db.execute("UPDATE facts SET active = 1 WHERE id = ?", (cursor.lastrowid,))
    return fact, True


def _forget(db: sqlite3.Connection, session: Session, key: str, value: str | None = None) -> bool:
    today = _today(session).isoformat()
    cursor = db.execute(
        """UPDATE facts SET active = 0, forgotten_on = ?
           WHERE customer_id = ? AND key = ? AND active = 1 AND date <= ?
             AND (? IS NULL OR value = ?)""",
        (today, session.customer_id, key, today, value, value),
    )
    return cursor.rowcount == 1


@dataclass(frozen=True)
class Refusal:
    key: str | None
    code: str


@dataclass
class Observation:
    """Only newly appended facts and actually withdrawn keys count as changes."""

    stored: list[Fact] = field(default_factory=list)
    forgotten: list[str] = field(default_factory=list)
    refused: list[Refusal] = field(default_factory=list)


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
            saved, _ = _save(db, fact, explicit=True)
            return saved

    def forget(self, session: Session, key: str) -> bool:
        if self._memory is None and not self.path.exists():
            return False
        with self._connection(write=True) as db:
            return _forget(db, session, key)

    def observe(
        self,
        session: Session,
        message: str,
        message_id: str | int,
        model_call: ModelCall | None = None,
    ) -> Observation:
        """Extract outside the lock. Decide consent and apply changes in one transaction."""
        plan = extract(message, model_call)
        if plan.refusal:
            return Observation(refused=[Refusal(None, plan.refusal)])
        result = Observation()
        if not plan.preferences and not plan.forget:
            return result

        number = str(message_id).removeprefix("m")
        source = f"{session.thread_id}/m{number}"
        try:
            _check_source(source)
        except MemoryRejected as exc:
            keys = [*plan.preferences, *plan.forget]
            return Observation(refused=[Refusal(key, exc.code) for key in keys])
        if not plan.explicit and self._memory is None and not self.path.exists():
            return Observation(refused=[Refusal(key, "no_consent") for key in plan.preferences])

        with self._connection(write=True) as db:
            for key, value in plan.forget.items():
                if _forget(db, session, key, value):
                    result.forgotten.append(key)
            for key, value in plan.preferences.items():
                fact = Fact(
                    customer_id=session.customer_id,
                    key=key,
                    value=value,
                    source=source,
                    date=_today(session),
                    active=True,
                )
                try:
                    _check_write(session, fact)
                    saved, created = _save(db, fact, explicit=plan.explicit)
                    if created:
                        result.stored.append(saved)
                except MemoryRejected as exc:
                    result.refused.append(Refusal(key, exc.code))
        return result

    def forget_all(self, session: Session) -> int:
        """Deactivate the customer's known preferences atomically, preserving the audit history."""
        if self._memory is None and not self.path.exists():
            return 0
        with self._connection(write=True) as db:
            date = _today(session).isoformat()
            return db.execute(
                "UPDATE facts SET active=0,forgotten_on=? WHERE customer_id=? AND active=1 AND date<=?",
                (date, session.customer_id, date),
            ).rowcount

    def current(self, session: Session) -> list[Fact]:
        """Active facts the agent can actually recall at the selected time."""
        return [f for f in self.history(session) if f.active and _fresh(f, _today(session))]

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


def observe(
    session: Session, message: str, message_id: str | int, model_call: ModelCall | None = None
) -> Observation:
    return _default().observe(session, message, message_id, model_call)
