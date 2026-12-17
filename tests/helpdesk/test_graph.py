"""The LangGraph layer: where a thread waits, and how it continues."""

import pytest

from gomay.harness.session import Session as Thread
from gomay.helpdesk.shop.business import Refused
from gomay.models.scripted import call, say

from .scripts import ORDER, PASS, REFUND, app_at, approval, lookup, plan, returns

DONE = [say("Đã hoàn 890.000 đ cho đơn GM1024, mã GD24."), PASS]


def place(app, session):
    """Nodes that run next for this thread."""
    return app.graph.graph.get_state(app.graph._config(session, "R24")).next


def written(app):
    return [o["record_id"] for o in app.shop.snapshot()["operations"]]


def test_waits_at_interrupt_and_continues_in_a_new_process(tmp_path, session):
    app = app_at(tmp_path, *returns())
    assert app.graph.run_turn(session, REFUND).status == "WAIT_APPROVAL"
    assert place(app, session) == ("approval",) and written(app) == []

    fresh = app_at(tmp_path, *DONE)
    assert place(fresh, session) == ("approval",)
    turn = fresh.graph.resume(session, approval(session))
    assert turn.status == "DONE" and written(fresh) == ["GD24"]
    assert place(fresh, session) == ()


def test_rejection_ends_the_graph_without_a_write(tmp_path, session):
    app = app_at(tmp_path, *returns())
    app.graph.run_turn(session, REFUND)
    assert app.graph.resume(session, approval(session, decision="reject")).status == "DENIED"
    assert place(app, session) == () and written(app) == []


def test_unrelated_question_keeps_the_request_waiting(tmp_path, session):
    chat = [plan(), say("Chào bạn.")]
    app = app_at(tmp_path, *returns(), *chat, *DONE)
    app.graph.run_turn(session, REFUND)
    later = session.model_copy(update={"run_id": "later"})
    assert app.graph.run_turn(later, "Chào shop").status == "DONE"
    assert place(app, session) == ("approval",)
    assert app.graph.resume(session, approval(session)).status == "DONE"
    assert written(app) == ["GD24"]


def test_changing_their_mind_leaves_nothing_to_approve(tmp_path, session):
    app = app_at(tmp_path, *returns(), plan(), say("Mình đã hủy yêu cầu."))
    app.graph.run_turn(session, REFUND)
    app.graph.run_turn(session, "Thôi, mình không hoàn nữa")
    assert place(app, session) == ()
    with pytest.raises(ValueError):
        app.graph.resume(session, approval(session))
    assert written(app) == []


def test_wrong_role_does_not_use_up_the_request(tmp_path, session):
    app = app_at(tmp_path, *returns(), *DONE)
    app.graph.run_turn(session, REFUND)
    staff = approval(session).model_copy(update={"role": "staff", "actor_id": "S01"})
    with pytest.raises(Refused):
        app.graph.resume(session, staff)
    assert written(app) == []
    assert app.graph.resume(session, approval(session)).status == "DONE"


def test_power_loss_during_the_write_is_settled_once(tmp_path, session, monkeypatch):
    class PowerLoss(BaseException):
        pass

    original = Thread.append

    def cut(thread, event_type, **data):
        if event_type == "tool.result":
            raise PowerLoss
        return original(thread, event_type, **data)

    app = app_at(tmp_path, *returns(), *DONE)
    app.graph.run_turn(session, REFUND)
    with monkeypatch.context() as patch, pytest.raises(PowerLoss):
        patch.setattr(Thread, "append", cut)
        app.graph.resume(session, approval(session))
    fresh = app_at(tmp_path, *DONE)
    assert place(fresh, session) == ("execute",)
    assert fresh.graph.resume(session, approval(session)).status == "DONE"
    assert written(fresh) == ["GD24"]


def test_lost_checkpoint_costs_nothing(tmp_path, session):
    app = app_at(tmp_path, *returns())
    app.graph.run_turn(session, REFUND)
    for file in tmp_path.glob("graph.db*"):
        file.unlink()
    fresh = app_at(tmp_path, *DONE)
    assert fresh.graph.resume(session, approval(session)).status == "DONE"
    assert written(fresh) == ["GD24"]


def test_customers_with_the_same_thread_name_do_not_meet(tmp_path, session):
    script = [plan("order_status", "read_order", "GM1025"), call(lookup("GM1025")), say(ORDER)]
    app = app_at(tmp_path, *returns(), *script)
    app.graph.run_turn(session, REFUND)
    other = session.model_copy(update={"customer_id": "C02"})
    assert app.graph.run_turn(other, "Xem đơn GM1025").status == "DONE"
    assert place(app, session) == ("approval",) and place(app, other) == ()


def test_diagram_shows_the_real_nodes(tmp_path):
    chart = app_at(tmp_path).graph.mermaid()
    assert all(node in chart for node in ("converse", "approval", "execute"))
