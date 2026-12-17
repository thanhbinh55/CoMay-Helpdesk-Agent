import pytest

from gomay.helpdesk.desk import DeskError
from gomay.models.scripted import say

from .scripts import PASS, REFUND, app_at, approval, returns


def test_reconcile_is_read_only_and_requires_manager_and_exact_receipt(
    tmp_path, session, monkeypatch
):
    app = app_at(tmp_path, *returns(), say("Đã hoàn 890.000 đ, mã GD24."), PASS)
    waiting = app.graph.run_turn(session, REFUND)
    app.graph.resume(session, approval(session, waiting.request_id))
    original = app.shop.snapshot()
    desk = app.agent.desk
    case = desk.open(session, "unknown", "Kiểm tra", request_id=waiting.request_id)
    desk.claim(case.case_id, "S01")
    with pytest.raises(DeskError, match="quản lý"):
        desk.reconcile(case.case_id, "S01", app.shop)
    desk.transfer(case.case_id, "S01", "M01")
    with monkeypatch.context() as patch:
        patch.setattr(app.shop, "dispatch", lambda *args: None)
        with pytest.raises(DeskError, match="Vẫn khóa"):
            desk.reconcile(case.case_id, "M01", app.shop)
    assert desk.unsettled_request(session.customer_id) == waiting.request_id
    assert desk.reconcile(case.case_id, "M01", app.shop) == "GD24"
    assert desk.unsettled_request(session.customer_id) is None
    assert desk.resolve(case.case_id, "M01").details["reconciled"]["record_id"] == "GD24"
    assert app.shop.snapshot() == original
