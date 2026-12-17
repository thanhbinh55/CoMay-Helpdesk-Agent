"""Per-turn limits, tool evidence and short conversation history."""

import re
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field
from uuid import uuid4

from gomay.contracts.agent import Session, Turn
from gomay.contracts.knowledge import Fact
from gomay.contracts.quality import Event
from gomay.contracts.shop import ToolCall, ToolResult

from .planner import PHONE, Model

MAX_MODEL = 8
MAX_TOOLS = 12


class StopTurn(Exception):
    def __init__(self, status: str, message: str):
        self.turn = Turn(status=status, message=message)
        super().__init__(message)


def call_id() -> str:
    return uuid4().hex


@dataclass
class Run:
    session: Session
    model: Model
    dispatch: Callable
    emit: Callable[[Event], None] | None
    model_calls: int = 0
    tool_calls: int = 0
    evidence: list[ToolResult] = field(default_factory=list)
    _previous: list[tuple] = field(default_factory=list)

    def event(self, name: str, *, request_id=None, actor="agent", audit=False, **details):
        if self.emit:
            self.emit(
                Event(
                    run_id=self.session.run_id,
                    seq=1,
                    at=self.session.as_of,
                    channel="audit" if audit else "trace",
                    event=name,
                    call_id=None,
                    request_id=request_id,
                    actor_id=actor,
                    details=details,
                )
            )

    def model_call(self, purpose: str, payload: dict) -> dict:
        if self.model_calls >= MAX_MODEL:
            raise StopTurn("LIMITED", "Đã đạt giới hạn 8 lần gọi model.")
        self.model_calls += 1
        self.event("model", purpose=purpose, attempt=self.model_calls)
        return self.model(purpose, payload)

    def call(self, call: ToolCall, **trusted) -> ToolResult:
        if self.tool_calls >= MAX_TOOLS:
            raise StopTurn("LIMITED", "Đã đạt giới hạn 12 lần gọi công cụ.")
        action = (call.name, call.args)
        if (
            len(self._previous) == 2
            and self._previous[0] == self._previous[1]
            and self._previous[-1][0] == action
        ):
            self.event("loop_guard", name_of_tool=call.name)
            raise StopTurn(
                "LIMITED", "Dừng trước lần gọi thứ ba vì hai kết quả liên tiếp giống nhau."
            )
        self.tool_calls += 1
        result = self.dispatch(self.session, call, **trusted)
        if result.call_id != call.call_id or result.name != call.name:
            raise StopTurn("HUMAN_PENDING", "Cần kiểm tra lại kết quả công cụ.")
        self.evidence.append(result)
        self._previous = [*self._previous[-1:], (action, result.model_dump(exclude={"call_id"}))]
        return result

    def read(self, call: ToolCall, *, retry=True) -> ToolResult:
        result = self.call(call)
        if retry and not result.ok and result.error == "TIMEOUT":
            result = self.call(call.model_copy(update={"call_id": call_id()}))
        return result


def redact(text: str) -> str:
    text = PHONE.sub("[điện thoại]", text)
    return re.sub(r"(?i)\b(?:sk-|bearer\s+)\S+", "[đã ẩn]", text)


class Conversations:
    """Short history is scoped to customer and thread. Only preferences span threads."""

    def __init__(self, db: sqlite3.Connection):
        self.db = db
        db.execute("""CREATE TABLE IF NOT EXISTS turns (
            id INTEGER PRIMARY KEY, customer TEXT, thread TEXT, question TEXT, answer TEXT
        )""")
        db.execute("""CREATE TABLE IF NOT EXISTS preferences (
            customer TEXT PRIMARY KEY, fact TEXT
        )""")

    def history(self, session: Session) -> list[dict]:
        rows = self.db.execute(
            "SELECT question,answer FROM turns WHERE customer=? AND thread=? ORDER BY id DESC LIMIT 4",
            (session.customer_id, session.thread_id),
        ).fetchall()
        return [
            {"role": role, "content": content, "call_id": None}
            for question, answer in reversed(rows)
            for role, content in (("user", question), ("assistant", answer))
        ]

    def next_source(self, session: Session) -> str:
        count = self.db.execute(
            "SELECT count(*) FROM turns WHERE customer=? AND thread=?",
            (session.customer_id, session.thread_id),
        ).fetchone()[0]
        return f"{session.thread_id}/m{count * 2 + 1}"

    def append(self, session: Session, message: str, turn: Turn):
        with self.db:
            self.db.execute(
                "INSERT INTO turns (customer,thread,question,answer) VALUES (?,?,?,?)",
                (
                    session.customer_id,
                    session.thread_id,
                    redact(message)[:1500],
                    redact(turn.message)[:1500],
                ),
            )

    def remember(self, session: Session, fact: Fact) -> Fact:
        """Offline E03 fixture used until a memory store is connected."""
        with self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO preferences VALUES (?,?)",
                (session.customer_id, fact.model_dump_json()),
            )
        return fact

    def recall(self, session: Session, query: str) -> list[Fact]:
        row = self.db.execute(
            "SELECT fact FROM preferences WHERE customer=?", (session.customer_id,)
        ).fetchone()
        return [Fact.model_validate_json(row[0])] if row else []
