import json
import threading
from concurrent.futures import ThreadPoolExecutor, TimeoutError

import pytest

from gomay.contracts.quality import Event
from gomay.harness.abort import AbortSignal
from gomay.helpdesk.app import build_app
from gomay.helpdesk.events import EventSink
from gomay.models.scripted import ScriptedModel, call, say

from .scripts import PASS, REFUND, app_at, approval, plan, refund, returns


def test_many_customers_share_an_agent_without_sharing_history_or_phones(tmp_path, session):
    n = 8
    ready = threading.Barrier(n)

    def answer(messages):
        if messages[-1].context is None:
            ready.wait(timeout=5)
            return plan()
        return say(messages[-1].content.split()[0])

    model = ScriptedModel([answer], repeat_last=True)
    app = build_app(model, home=tmp_path)

    def customer(i):
        person = session.model_copy(update={"customer_id": f"C{i}", "run_id": f"A{i}"})
        number = f"090000000{i}"
        turn = app.agent.run_turn(person, f"Khách{i} {number}")
        assert turn.status == "DONE" and turn.message == f"Khách{i}"
        assert app.agent.last_phone == number
        assert len(app.agent.open_thread(person).of_type("user.message")) == 1

    with ThreadPoolExecutor(n) as pool:
        list(pool.map(customer, range(n)))
    assert len(model.calls) == n * 2
    assert app.agent.last_phone is None


def test_same_thread_turns_are_serial(tmp_path, session):
    app = app_at(tmp_path, plan(), say("Một"), plan(), say("Hai"))
    with ThreadPoolExecutor(2) as pool:
        turns = list(pool.map(lambda text: app.agent.run_turn(session, text), ["A", "B"]))
    assert {t.message for t in turns} == {"Một", "Hai"}
    thread = app.agent.open_thread(session)
    assert [e.turn for e in thread.of_type("turn.completed")] == [1, 2]
    assert [e.seq for e in thread.events] == list(range(len(thread.events)))


def test_staff_approval_and_next_message_are_serial_even_across_hosts(
    tmp_path, session, monkeypatch
):
    app = app_at(tmp_path, *returns(), say("Đã hoàn tiền GD24."), PASS)
    assert app.agent.run_turn(session, REFUND).status == "WAIT_APPROVAL"
    next_host = app_at(tmp_path, plan(), say("Đã ghi nhận tin nhắn."))
    started = threading.Event()
    release = threading.Event()
    original = app.shop.record_decision

    def paused(*args):
        original(*args)
        started.set()
        assert release.wait(timeout=5)

    monkeypatch.setattr(app.shop, "record_decision", paused)
    with ThreadPoolExecutor(2) as pool:
        approved = pool.submit(app.agent.resume, session, approval(session))
        assert started.wait(timeout=5)
        later = pool.submit(next_host.agent.run_turn, session, "Thôi")
        try:
            with pytest.raises(TimeoutError):
                later.result(timeout=0.15)
        finally:
            release.set()
        assert approved.result().status == "DONE"
        assert later.result().status == "DONE"
    assert len(app.shop.snapshot()["operations"]) == 1
    assert len(app.agent.open_thread(session).of_type("approval.decided")) == 1


def test_customer_can_stop_a_write_while_model_is_planning(tmp_path, session):
    def during(messages):
        assert app.agent.steer(session, "Thôi. Liên hệ 0901234567.")
        return call(refund())

    app = app_at(tmp_path, *returns()[:-1], during, plan(), say("Đã dừng."))
    assert not app.agent.steer(session, "Chưa vào lượt")
    turn = app.agent.run_turn(session, REFUND)
    assert turn.status == "DONE" and not app.agent.pending()
    assert len(app.agent.open_thread(session).of_type("user.message")) == 2
    assert "0901234567" not in str(app.agent.model.calls)
    assert not app.agent.steer(session, "Hết lượt")


@pytest.mark.parametrize("writing", [True, False])
def test_abort_during_model_cannot_submit_or_send_final(tmp_path, session, writing):
    signal = AbortSignal()

    def interrupt(messages):
        signal.abort()
        return call(refund()) if writing else say("Bỏ qua câu này")

    app = app_at(tmp_path, *returns()[:-1], interrupt, plan(), say("Chào."))
    turn = app.agent.run_turn(session, REFUND, signal=signal)
    assert turn.status == "LIMITED" and "Bỏ qua" not in turn.message
    assert not app.agent.pending()
    assert app.agent.run_turn(session, "Chào").status == "DONE"


def test_event_numbers_survive_restart_and_interleaved_sinks(tmp_path, session):
    event = Event(
        run_id=session.run_id,
        seq=1,
        at=session.as_of,
        channel="audit",
        event="tool",
        actor_id="agent",
        call_id=None,
        request_id=None,
        details={},
    )
    first = EventSink(tmp_path)
    first.emit(event)
    second = EventSink(tmp_path)
    second.emit(event.model_copy(update={"channel": "trace"}))
    first.emit(event)
    EventSink(tmp_path).emit(event)
    numbers = [
        json.loads(line)["seq"]
        for p in tmp_path.rglob("*.jsonl")
        for line in p.read_text().splitlines()
    ]
    assert sorted(numbers) == [1, 2, 3, 4]


def test_event_number_ignores_only_a_torn_tail(tmp_path, session):
    event = Event(
        run_id=session.run_id,
        seq=1,
        at=session.as_of,
        channel="trace",
        event="turn",
        actor_id="agent",
        call_id=None,
        request_id=None,
        details={},
    )
    EventSink(tmp_path).emit(event)
    path = tmp_path / session.run_id / "trace.jsonl"
    with path.open("ab") as file:
        file.write(b'{"seq":2,"details":"')
    EventSink(tmp_path).emit(event)
    assert [json.loads(line)["seq"] for line in path.read_text().splitlines()] == [1, 2]


def test_steer_after_last_answer_does_not_swallow_a_new_turn(tmp_path, session):
    accepted = []

    def observe(e):
        if e.type == "turn.completed":
            accepted.append(app.agent.steer(session, "Lời nhắn sau cùng"))

    app = app_at(tmp_path, plan(), say("Chào"), observers=[observe])
    app.agent.run_turn(session, "Xin chào")
    assert accepted == [False]
