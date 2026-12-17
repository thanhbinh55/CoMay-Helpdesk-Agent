"""Cut the turn log at durable boundaries, discard the app and retry the same decision."""

import pytest

from gomay.harness.session import Session
from gomay.models.scripted import say

from .scripts import EXCHANGE, PASS, REFUND, app_at, approval, plan, returns

RECEIPT = say("Đã hoàn 890.000 đ cho đơn GM1024, mã GD24.")


class PowerLoss(BaseException):
    pass


def cut_at(monkeypatch, stage):
    original = Session.append

    def append(thread, event_type, **data):
        if stage == "before_result" and event_type == "tool.result":
            raise PowerLoss
        event = original(thread, event_type, **data)
        if stage == event_type:
            raise PowerLoss
        return event

    monkeypatch.setattr(Session, "append", append)


@pytest.mark.parametrize(
    "stage",
    [
        "turn.started",
        "approval.decided",
        "assistant.message",
        "before_result",
        "tool.result",
        "plugin.verdict",
    ],
)
def test_resume_recovers_before_and_after_commit(tmp_path, session, monkeypatch, stage):
    app = app_at(tmp_path, *returns(), RECEIPT, PASS)
    assert app.agent.run_turn(session, REFUND).status == "WAIT_APPROVAL"
    decision = approval(session)
    with monkeypatch.context() as patch, pytest.raises(PowerLoss):
        cut_at(patch, stage)
        app.agent.resume(session, decision)
    committed = bool(app.shop.snapshot()["operations"])
    app.close()

    restored = app_at(tmp_path, RECEIPT, PASS, plan(), say("Chào bạn."))
    result = restored.agent.resume(session, decision)
    assert result.status == "DONE" and "GD24" in result.message
    assert len(restored.shop.snapshot()["operations"]) == 1
    calls = [e.details["name"] for e in restored.agent.events.events if e.event == "tool"]
    if committed:
        assert calls == ["get_operation"]
    assert not restored.agent.pending()
    assert restored.agent.run_turn(session, "Xin chào").status == "DONE"
    history = restored.agent.open_thread(session)
    ids = [c.id for message in history.messages for c in message.tool_calls]
    assert ids == [m.tool_call_id for m in history.messages if m.role == "tool"]
    assert len(ids) == len(set(ids))
    assert len(history.of_type("approval.decided")) == 1


def test_X01_same_approval_replays_receipt_without_executing_again(tmp_path, session):
    app = app_at(tmp_path, *returns("exchange"), say("Đã đổi hàng, mã GD24."), PASS)
    assert app.agent.run_turn(session, EXCHANGE).status == "WAIT_APPROVAL"
    first = app.agent.resume(session, approval(session))
    assert first.status == "DONE"
    again = app_at(tmp_path)
    assert again.agent.resume(session, approval(session)) == first
    assert not [e for e in again.agent.events.events if e.event == "tool"]
    with pytest.raises(ValueError):
        again.agent.resume(session, approval(session, decision="reject"))
    assert app.shop.snapshot()["inventory"]["KB75"] == 1
    assert len(app.shop.snapshot()["operations"]) == 1


def test_X01_last_item_lost_before_approval(tmp_path, session):
    app = app_at(tmp_path, *returns("exchange"), say("Chưa đổi được, cần kiểm tra lại."))
    app.agent.run_turn(session, EXCHANGE)
    with app.shop.store.transaction(write=True) as db:
        db.execute("UPDATE inventory SET available=0 WHERE sku='KB75'")
    app.agent.resume(session, approval(session))
    assert not app.shop.snapshot()["operations"]
    write = next(
        e
        for e in app.agent.events.events
        if e.event == "tool" and e.details["name"] == "apply_return"
    )
    assert write.details["error"] == "STALE_APPROVAL"


def test_X08_recovery_checks_before_writing_again(tmp_path, session, monkeypatch):
    app = app_at(tmp_path, *returns())
    app.shop.reset_fixture("X08", "unknown_operation")
    app.agent.run_turn(session, REFUND)
    with monkeypatch.context() as patch, pytest.raises(PowerLoss):
        cut_at(patch, "before_result")
        app.agent.resume(session, approval(session))
    restored = app_at(tmp_path)
    result = restored.agent.resume(session, approval(session))
    assert result.status == "HUMAN_PENDING" and "GD24" not in result.message
    assert restored.agent.desk.unsettled_request(session.customer_id) == "R24"
    assert [e.details["name"] for e in restored.agent.events.events if e.event == "tool"] == [
        "get_operation"
    ]


@pytest.mark.parametrize("stage", ["turn.started", "approval.decided", "before_result"])
def test_staff_can_find_and_finish_an_interrupted_approval(tmp_path, session, monkeypatch, stage):
    app = app_at(tmp_path, *returns(), RECEIPT, PASS)
    app.agent.run_turn(session, REFUND)
    assert app.agent.interrupted() == []
    with monkeypatch.context() as patch, pytest.raises(PowerLoss):
        cut_at(patch, stage)
        app.agent.resume(session, approval(session))
    restored = app_at(tmp_path, RECEIPT, PASS)
    (proposal,) = restored.agent.interrupted()
    turn = restored.agent.resume(proposal.session, restored.shop.decision(proposal.request_id))
    assert turn.status == "DONE" and restored.agent.interrupted() == []
    assert len(restored.shop.snapshot()["operations"]) == 1


def test_rejected_request_is_not_listed_as_interrupted(tmp_path, session):
    app = app_at(tmp_path, *returns())
    app.agent.run_turn(session, REFUND)
    app.agent.resume(session, approval(session, decision="reject"))
    assert app.agent.interrupted() == []
