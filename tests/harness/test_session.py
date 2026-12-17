import json

import pytest

from gomay.harness.context import ContextManager
from gomay.harness.loop import AgentLoop
from gomay.harness.session import Session, SessionError, SessionStore
from gomay.harness.text import estimate_tokens, truncate_middle
from gomay.harness.types import Message, Usage
from gomay.models.base import ModelError, ModelInfo
from gomay.models.scripted import ScriptedModel, call, say

LOOK = call(("look", {"item": "a"}))
LONG = "Khách hỏi chi tiết về bàn phím và shop tư vấn. " * 20


@pytest.fixture
def store(tmp_path):
    return SessionStore(tmp_path)


@pytest.fixture
def talk(registry):
    def run(session, *turns, text="hỏi", plugins=()):
        return AgentLoop(ScriptedModel(turns), registry, "s", plugins=plugins).run(session, text)

    return run


def test_reload_rebuilds_the_same_history(store, talk):
    session = store.create("T1")
    talk(session, LOOK, say("xong"))
    loaded = store.load("T1")
    assert (loaded.messages, loaded.events, loaded.usage) == (
        session.messages,
        session.events,
        session.usage,
    )
    talk(loaded, say("tiếp"))
    assert store.load("T1").turn == 2
    assert (session.path.stat().st_mode & 0o777) == 0o600


def test_half_written_line_is_dropped(store, talk):
    session = store.create("T1")
    talk(session, say("xong"))
    with session.path.open("ab") as file:
        file.write(b'{"seq": 99, "ts": "gi')
    talk(store.load("T1"), say("tiếp"))
    assert store.load("T1").turn == 2


@pytest.mark.parametrize(
    "damage",
    [
        lambda lines: lines[:1] + ["{hỏng"] + lines[2:],
        lambda lines: lines[:1] + lines[2:],
        lambda lines: [lines[0].replace('"version": 3', '"version": 99')] + lines[1:],
        lambda lines: [],
    ],
)
def test_damaged_log_is_refused(damage, store, talk):
    session = store.create("T1")
    talk(session, say("xong"))
    lines = session.path.read_text(encoding="utf-8").splitlines()
    session.path.write_text("".join(f"{x}\n" for x in damage(lines)), encoding="utf-8")
    with pytest.raises(SessionError):
        store.load("T1")


def test_two_writers_are_detected(store, talk):
    first = store.create("T1")
    talk(first, say("một"))
    second = store.load("T1")
    talk(first, say("hai"))
    with pytest.raises(SessionError, match="cửa sổ khác"):
        talk(second, say("ba"))


def test_crash_in_the_middle_of_a_tool_is_repaired(store, talk):
    session = store.create("T1")
    session.start_turn("hỏi")
    session.append("user.message", content="hỏi", context={})
    calls = [
        {"id": "t1", "name": "look", "arguments": "{}"},
        {"id": "t2", "name": "look", "arguments": "{}"},
    ]
    session.append("assistant.message", content="", tool_calls=calls, finish_reason="tool_calls")
    session.append("tool.started", call_id="t1", name="look", arguments="{}")
    loaded = store.load("T1")
    talk(loaded, say("tiếp"))
    errors = [json.loads(m.content)["error"] for m in loaded.messages if m.role == "tool"]
    assert errors == ["outcome_unknown", "not_started"]


def test_undo_and_fork(store, talk):
    session = store.create("T1")
    talk(session, say("một"), text="câu 1")
    talk(session, say("hai"), text="câu 2")
    child = store.fork(session, through_turn=1)
    assert session.undo() == "câu 2" and session.undo() == "câu 1" and session.undo() is None
    assert len(store.load("T1").of_type("user.message")) == 2, "the log keeps what was undone"
    assert [m.content for m in store.load(child.thread_id).messages] == ["câu 1", "một"]


@pytest.mark.parametrize("name", ["", ".", "../x", "a/b", "c:x"])
def test_thread_names_cannot_leave_the_folder(name, store):
    with pytest.raises(SessionError):
        store.path(name)


def test_unknown_event_type_is_refused():
    with pytest.raises(ValueError):
        Session("t").append("something.else")
    Session("t").append("plugin.anything", value=1)


def test_replaced_draft_leaves_one_answer_in_history():
    session = Session("t")
    session.start_turn("hỏi")
    session.append("user.message", content="hỏi", context={})
    session.append("assistant.message", content="nháp sai", tool_calls=[], finish_reason="stop")
    session.append(
        "assistant.message", content="câu gửi khách", tool_calls=[], finish_reason="harness"
    )
    assert [m.content for m in session.messages] == ["hỏi", "câu gửi khách"]


class Summarizer:
    """Writes a handoff note when asked for one, otherwise answers at length."""

    def __init__(self, summary=None, window=4_000):
        self.info = ModelInfo("nhỏ", window, max_output_tokens=500)
        self.summary = summary or say("Khách cần đổi GM1024 nếu hết hàng [doi-tra#1].")
        self.requests = []

    def complete(self, system, messages, **options):
        if "bản bàn giao" in messages[-1].content:
            if isinstance(self.summary, Exception):
                raise self.summary
            return self.summary
        self.requests.append(list(messages))
        return say("trả lời " + LONG, usage=Usage(1, 0, 0, 20))


@pytest.mark.parametrize(
    "summary", [None, ModelError("timeout", "x"), say("cụt", finish_reason="length")]
)
def test_long_history_is_compacted_and_still_usable(summary, registry):
    model = Summarizer(summary)
    session = Session("t")
    loop = AgentLoop(model, registry, "s", plugins=[ContextManager(headroom=200)])
    for number in range(8):
        loop.run(session, f"câu {number}: {LONG}")
    compacted = session.of_type("history.compacted")
    assert compacted and all(e.data["tokens_after"] < e.data["tokens_before"] for e in compacted)
    assert compacted[0].data["source"] == ("model" if summary is None else "rules")
    assert session.messages[0].content.startswith("[harness] Đây là bản tóm tắt")
    assert "câu 7" in model.requests[-1][-1].content


def test_server_overflow_compacts_once_and_retries(registry):
    calls = iter([say("một"), ModelError("context_overflow", "x"), say("tóm tắt"), say("hai")])

    class Model:
        info = ModelInfo("m", 100_000)

        def complete(self, *args, **options):
            reply = next(calls)
            if isinstance(reply, Exception):
                raise reply
            return reply

    session = Session("t")
    loop = AgentLoop(Model(), registry, "s", plugins=[ContextManager()])
    loop.run(session, f"câu 1 {LONG}")
    assert loop.run(session, "câu 2").answer == "hai"
    assert len(session.of_type("history.compacted")) == 1


def test_text_helpers():
    assert estimate_tokens("đổi trả") > estimate_tokens("doi tra")
    cut = truncate_middle("a" * 100 + "z" * 100, 30)
    assert cut.startswith("a" * 20) and cut.endswith("z" * 10) and "170" in cut
    assert not Message("user", "x").from_customer and Message("user", "x", context={}).from_customer
