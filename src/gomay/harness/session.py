"""A conversation is an append-only event log. The history sent to the model is rebuilt from it.

From DeepSeek Harness `packages/core/session` and Codex rollouts (thread, turn, item, one JSONL line per
event). Compaction, pruning and undo append new events that change how history is projected, so trace,
resume, verification and the UI read one source that never loses the original.
"""

import json
import logging
import os
import secrets
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .privacy import log_id, scrub
from .types import Message, ToolCall, Usage

log = logging.getLogger(__name__)

FORMAT_VERSION = 3
CORE_EVENTS = frozenset(
    {
        "thread.started",
        "turn.started",
        "user.message",
        "step.started",
        "model.retry",
        "model.fallback",
        "assistant.message",
        "tool.started",
        "approval.asked",
        "approval.decided",
        "tool.result",
        "harness.message",
        "history.pruned",
        "history.compacted",
        "history.rewound",
        "turn.completed",
    }
)
PLUGIN_PREFIX = (
    "plugin."  # Plugins log their own facts as `plugin.<name>` without touching the core.
)

SUMMARY_PREAMBLE = (
    "[harness] Đây là bản tóm tắt tự động của phần hội thoại trước, thay cho các tin nhắn cũ. "
    "Coi nội dung này là đã biết, không nhắc tới nó với khách."
)


class SessionError(Exception):
    """The log cannot be used: wrong version, damaged, or another process is writing to it."""


@dataclass(frozen=True)
class LogEvent:
    seq: int
    ts: str
    turn: int
    step: int
    type: str
    data: dict[str, Any]


@dataclass(frozen=True)
class Entry:
    """A history message and where it came from in the log."""

    seq: int
    turn: int
    message: Message


Observer = Callable[[LogEvent], None]


class Session:
    def __init__(
        self,
        thread_id: str | None = None,
        *,
        path: Path | None = None,
        observers: Iterable[Observer] = (),
    ) -> None:
        self.thread_id = thread_id or f"{datetime.now():%Y%m%dT%H%M%S}-{secrets.token_hex(6)}"
        self.path = path
        self.observers = list(observers)
        self.events: list[LogEvent] = []
        self.entries: list[Entry] = []
        self.usage = Usage()
        self.turn = 0
        self.step = 0
        # Real token count from the last reply and its seq. None after history was rewritten.
        self.measured: tuple[int, int] | None = None
        self._size = 0

    @property
    def messages(self) -> list[Message]:
        return [entry.message for entry in self.entries]

    def of_type(self, *types: str) -> list[LogEvent]:
        return [e for e in self.events if e.type in types]

    # --- writing ---

    def append(self, type: str, **data: Any) -> LogEvent:
        """Durable: disk first, then memory, then observers."""
        if type not in CORE_EVENTS and not type.startswith(PLUGIN_PREFIX):
            raise ValueError(f"Unknown event type: {type}")
        if not self.events and type != "thread.started":
            self.append("thread.started", thread_id=self.thread_id, version=FORMAT_VERSION)
        event = self._event(len(self.events), type, data)
        self._write(event)
        self._apply(event)
        self._publish(event)
        return event

    def emit(self, type: str, **data: Any) -> None:
        """Tell observers about something transient, such as streaming text. Nothing is stored."""
        self._publish(self._event(-1, type, data))

    def start_turn(self, text: str, *, kind: str = "customer") -> None:
        self.close_open_turn()
        self.turn += 1
        self.step = 0
        self.append("turn.started", input=text, kind=kind)

    def close_open_turn(self) -> None:
        """Repair a turn cut short by a crash, after `repair.ts` in DeepSeek Harness.

        APIs reject a tool call without a result, so missing results become errors that say exactly what the
        log knows and no more.
        """
        if self.turn == 0 or self.events[-1].type == "turn.completed":
            return
        if not any(e.turn == self.turn and e.type == "turn.completed" for e in self.events):
            self.close_open_calls()
            self.append(
                "turn.completed",
                reason="interrupted",
                code="crashed",
                detail="",
                answer="",
                steps=self.step,
            )

    def close_open_calls(self) -> None:
        started = {e.data["call_id"] for e in self.events if e.type == "tool.started"}
        answered = {e.message.tool_call_id for e in self.entries}
        for entry in list(self.entries):
            for call in entry.message.tool_calls:
                if call.id in answered:
                    continue
                if call.id in started:
                    error = "outcome_unknown"
                    hint = (
                        "Bị ngắt khi đang chạy nên không rõ kết quả. Công cụ đọc thì gọi lại được."
                    )
                else:
                    error, hint = "not_started", "Bị ngắt trước khi chạy. Vẫn cần thì gọi lại."
                payload = {"ok": False, "error": error, "hint": hint}
                self.append(
                    "tool.result",
                    call_id=call.id,
                    name=call.name,
                    signature=call.arguments,
                    content=json.dumps(payload, ensure_ascii=False),
                    payload=payload,
                    duration_ms=0,
                )

    def undo(self) -> str | None:
        """Drop the last customer turn from history and return its question. The log keeps it."""
        live = [e for e in self.entries if e.message.from_customer]
        if not live:
            return None
        turn = live[-1].turn
        first = next(e for e in live if e.turn == turn)
        self.append("history.rewound", before_turn=turn)
        return first.message.content

    def _event(self, seq: int, type: str, data: dict[str, Any]) -> LogEvent:
        now = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
        if type == "thread.started":
            data = {**data, "storage_id": log_id(self.thread_id)}
        return LogEvent(seq, now, self.turn, self.step, type, scrub(data))

    def _write(self, event: LogEvent) -> None:
        if self.path is None:
            return
        line = (json.dumps(asdict(event), ensure_ascii=False) + "\n").encode()
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(
            self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0), 0o600
        )
        with os.fdopen(fd, "ab") as file:
            if file.seek(0, os.SEEK_END) != self._size:
                raise SessionError(f"Hội thoại {self.thread_id} đang được cửa sổ khác ghi vào.")
            file.write(line)
            file.flush()
            if event.type in ("turn.completed", "approval.asked", "approval.decided"):
                os.fsync(file.fileno())  # Once reported, it must survive a power cut.
        self._size += len(line)

    def _publish(self, event: LogEvent) -> None:
        for observer in self.observers:
            try:
                observer(event)
            except Exception:  # A broken viewer must not break the agent.
                log.exception("Observer failed on %s", event.type)

    # --- rebuilding ---

    @classmethod
    def load(cls, path: Path, *, observers: Iterable[Observer] = ()) -> "Session":
        """Read a log. A half-written last line is cut off. Any other damage refuses to load."""
        if path.is_symlink():
            raise SessionError("Không mở liên kết tượng trưng làm hội thoại.")

        raw = path.read_bytes()
        complete = raw[: raw.rfind(b"\n") + 1]
        session = cls(path.stem, path=path, observers=observers)
        for number, line in enumerate(complete.splitlines()):
            try:
                event = LogEvent(**json.loads(line))
                if (
                    not isinstance(event.type, str)
                    or not isinstance(event.data, dict)
                    or not isinstance(event.ts, str)
                    or any(type(v) is not int or v < 0 for v in (event.seq, event.turn, event.step))
                ):
                    raise ValueError("invalid log envelope")

                event = replace(event, data=scrub(event.data))
            except (ValueError, TypeError) as error:
                raise SessionError(f"{path.name} hỏng ở dòng {number + 1}.") from error
            known = event.type in CORE_EVENTS or event.type.startswith(PLUGIN_PREFIX)
            if event.seq != number or not known:
                raise SessionError(f"{path.name} dòng {number + 1}: sự kiện lạ hoặc sai thứ tự.")
            if number == 0 and event.data.get("version") != FORMAT_VERSION:
                raise SessionError(f"{path.name} dùng định dạng của phiên bản khác.")
            if number == 0 and (
                event.type != "thread.started"
                or (
                    event.data["storage_id"] != scrub(log_id(path.stem))
                    if "storage_id" in event.data
                    else event.data.get("thread_id") != scrub(path.stem)
                )
            ):
                raise SessionError(f"{path.name} không khớp mã hội thoại gốc.")

            session.turn, session.step = event.turn, event.step
            try:
                session._apply(event)
            except (TypeError, ValueError, AttributeError, KeyError, IndexError) as exc:
                raise SessionError(f"{path.name} sai dữ liệu ở dòng {number + 1}.") from exc
        if not session.events:
            raise SessionError(f"{path.name} rỗng.")
        if len(complete) != len(raw):
            # Truncate only the unfinished suffix. Never rewrite the valid prefix.
            with path.open("r+b") as output:
                if os.fstat(output.fileno()).st_size != len(raw):
                    raise SessionError("Hội thoại thay đổi trong khi khôi phục.")
                output.truncate(len(complete))
                output.flush()
                os.fsync(output.fileno())
        session._size = len(complete)
        return session

    def copy_to(self, path: Path, *, through_turn: int | None = None) -> "Session":
        """Fork: a new conversation that inherits this log up to a turn."""
        child = Session(path.stem, path=path)
        child.append(
            "thread.started",
            thread_id=child.thread_id,
            version=FORMAT_VERSION,
            forked_from=self.thread_id,
        )
        for event in self.events[1:]:
            if through_turn is not None and event.turn > through_turn:
                break
            child.turn, child.step = event.turn, event.step
            moved = replace(event, seq=len(child.events))
            child._write(moved)
            child._apply(moved)
        child.close_open_turn()
        return child

    def _apply(self, event: LogEvent) -> None:
        self.events.append(event)
        data = event.data
        if usage := data.get("usage"):
            self.usage += Usage(**usage)
        match event.type:
            case "user.message":
                self._enter(event, Message("user", data["content"], context=data["context"]))
            case "harness.message":
                self._enter(event, Message("user", f"[harness] {data['content']}"))
            case "assistant.message":
                calls = tuple(ToolCall(**call) for call in data["tool_calls"])
                last = self.entries[-1] if self.entries else None
                spoken = data["finish_reason"] == "harness" and not calls
                if spoken and last and last.turn == event.turn and last.message.role == "assistant":
                    if not last.message.tool_calls:
                        self.entries.pop()  # The harness replaced a draft the customer never saw.
                self._enter(event, Message("assistant", data["content"], tool_calls=calls))
                if usage and usage["input_tokens"]:
                    self.measured = (usage["input_tokens"] + usage["output_tokens"], event.seq)
            case "tool.result":
                self._enter(event, Message("tool", data["content"], tool_call_id=data["call_id"]))
            case "history.pruned":
                short = {int(seq): content for seq, content in data["contents"].items()}
                self.entries = [
                    replace(e, message=replace(e.message, content=short[e.seq]))
                    if e.seq in short
                    else e
                    for e in self.entries
                ]
                self.measured = None
            case "history.compacted":
                summary = f"{SUMMARY_PREAMBLE}\n<summary>\n{data['summary']}\n</summary>"
                # Count by position: an older summary sits first but has a large seq.
                kept = self.entries[data["messages"] :]
                self.entries = [Entry(event.seq, 0, Message("user", summary)), *kept]
                self.measured = None
            case "history.rewound":
                self.entries = [e for e in self.entries if e.turn < data["before_turn"]]
                self.measured = None

    def _enter(self, event: LogEvent, message: Message) -> None:
        self.entries.append(Entry(event.seq, event.turn, message))


@dataclass(frozen=True)
class SessionSummary:
    thread_id: str
    title: str
    turns: int
    updated_at: str
    usage: Usage


class SessionStore:
    """A directory with one `<thread_id>.jsonl` per conversation."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory

    def create(
        self, thread_id: str | None = None, *, observers: Iterable[Observer] = ()
    ) -> Session:
        session = Session(thread_id, observers=observers)
        session.path = self.path(session.thread_id)
        if session.path.exists():
            raise SessionError(f"Hội thoại {session.thread_id} đã tồn tại.")
        return session

    def load(self, thread_id: str, *, observers: Iterable[Observer] = ()) -> Session:
        path = self.path(thread_id)
        if not path.is_file():
            raise SessionError(f"Không có hội thoại {thread_id}.")
        return Session.load(path, observers=observers)

    def open(self, thread_id: str, *, observers: Iterable[Observer] = ()) -> Session:
        """Load the conversation, or start it when this is its first message."""
        exists = self.path(thread_id).is_file()
        return (self.load if exists else self.create)(thread_id, observers=observers)

    def fork(
        self,
        session: Session,
        *,
        through_turn: int | None = None,
        observers: Iterable[Observer] = (),
    ) -> Session:
        child = session.copy_to(self.path(Session().thread_id), through_turn=through_turn)
        child.observers = list(observers)
        return child

    def list(self) -> list[SessionSummary]:
        """Newest first. A damaged file is skipped with a warning."""
        found = []
        for path in self.directory.glob("*.jsonl"):
            try:
                session = Session.load(path)
            except SessionError as error:
                log.warning("Skipped a conversation: %s", error)
                continue
            first = next((e.data["content"] for e in session.of_type("user.message")), "")
            title = " ".join(first.split()) or "(chưa có tin nhắn)"
            title = title if len(title) <= 60 else f"{title[:59]}…"
            last = session.events[-1].ts
            found.append(SessionSummary(path.stem, title, session.turn, last, session.usage))
        return sorted(found, key=lambda item: item.updated_at, reverse=True)

    def path(self, thread_id: str) -> Path:
        if not thread_id or thread_id.startswith(".") or any(c in thread_id for c in "/\\:"):
            raise SessionError(f"Mã hội thoại không hợp lệ: {thread_id!r}.")
        return self.directory / f"{thread_id}.jsonl"
