import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from gomay.helpdesk.desk import DeskError, StaffDesk
from gomay.models.scripted import call, say

from .scripts import ORDER, POLICY, QUESTION, app_at, lookup, plan, results, search


def test_X04_mcp_disconnect_cannot_read_directly(tmp_path, session):
    session = session.model_copy(update={"customer_id": "C02"})
    order = [plan("order_status", "read_order", "GM1025"), call(lookup("GM1025"))]
    app = app_at(tmp_path, *order, say(ORDER), *order, say("Mình chưa tra được."), use_mcp=True)
    try:
        assert app.agent.run_turn(session, "Xem đơn GM1025").message == ORDER
        trace = next(e for e in app.agent.events.events if e.event == "mcp")
        audit = next(e for e in app.agent.events.events if e.event == "tool")
        assert trace.call_id == trace.details["server_call_id"] == audit.call_id
        app.shop.close()
        turn = app.agent.run_turn(session, "Tra lại đơn GM1025")
        assert "vận chuyển" not in turn.message
        assert results(app, session)[-1]["error"] == "UNAVAILABLE"
        assert sum(e.event == "mcp" for e in app.agent.events.events) == 1
    finally:
        app.close()


def test_X05_rejected_twice_then_staff_takeover(tmp_path, session):
    bad = POLICY.replace("7 ngày", "30 ngày")
    app = app_at(tmp_path, plan("policy", "explain_policy"), call(search()), say(bad), say(bad))
    first = app.agent.run_turn(session, QUESTION)
    assert first.status == "HUMAN_PENDING" and "30 ngày" not in first.message
    case = app.agent.desk.current(session)
    assert case.case_id in first.message and len(case.details["failures"]) >= 2
    desks = [app.agent.desk, StaffDesk(tmp_path / "desk.db")]
    ready = threading.Barrier(2)

    def claim(i):
        ready.wait(timeout=3)
        try:
            return desks[i].claim(case.case_id, f"S{i}").assigned_to
        except DeskError:
            return None

    with ThreadPoolExecutor(2) as pool:
        (staff,) = [s for s in pool.map(claim, range(2)) if s]
    desk = desks[0]
    other = "S1" if staff == "S0" else "S0"
    with pytest.raises(DeskError):
        desk.reply(case.case_id, other, "Nhắn riêng.")
    with pytest.raises(DeskError):
        desk.resolve(case.case_id, other)
    before = app.shop.snapshot()
    turn = app.agent.run_turn(session, "Nhờ bạn hoàn tiền GM1024.")
    assert turn.status == "HUMAN_ACTIVE" and len(app.agent.model.calls) == 4
    thread = app.agent.open_thread(session)
    assert thread.of_type("user.message")[-1].data["content"] == "Nhờ bạn hoàn tiền GM1024."
    assert not any(e.turn == thread.turn for e in thread.of_type("assistant.message"))
    assert app.shop.snapshot() == before and not app.agent.pending()
    desk.reply(case.case_id, staff, "Mình sẽ hỗ trợ bạn.")
    assert not desk.unread(session.model_copy(update={"customer_id": "C02"}))
    assert desk.unread(session) == [(staff, "Mình sẽ hỗ trợ bạn.")]
    assert desk.unread(session) == []
    assert desk.resolve(case.case_id, staff).status == "RESOLVED"
    assert desk.current(session) is None
    assert (
        app_at(tmp_path, plan(), say("Chào bạn.")).agent.run_turn(session, "Chào").status == "DONE"
    )


def test_desk_two_connections_open_and_read_exactly_once(tmp_path, session):
    desks = [StaffDesk(tmp_path / "desk.db") for _ in range(2)]
    ready = threading.Barrier(2)

    def both(i):
        ready.wait(timeout=3)
        return desks[i].open(session, "problem", f"Thông tin {i}").case_id

    def read(i):
        ready.wait(timeout=3)
        return desks[i].unread(session)

    with ThreadPoolExecutor(2) as pool:
        assert list(pool.map(both, range(2))) == ["H1"] * 2
        assert set(desks[0].current(session).summary.splitlines()) == {"Thông tin 0", "Thông tin 1"}
        desk = desks[0]
        desk.claim("H1", "S1")
        for i in range(20):
            desk.reply("H1", "S1", str(i))
        assert sum(map(len, pool.map(read, range(2)))) == 20


def test_X06_invalid_json_stops_and_missing_order_asks(tmp_path, session):
    app = app_at(
        tmp_path,
        *[say("không có JSON")] * 3,
        plan("order_status", "clarify"),
        say("Bạn cho mình xin mã đơn nhé?"),
    )
    first = app.agent.run_turn(session, "Xem đơn giúp mình")
    assert first.status == "LIMITED" and len(app.agent.model.calls) == 3
    assert any(
        e.event == "triage_failed" and e.details["attempts"] == 3 for e in app.agent.events.events
    )
    second = app.agent.run_turn(session, "Đơn mình đi đến đâu rồi")
    assert second.status == "NEED_INPUT" and "mã đơn" in second.message
    assert not results(app, session)
