import pytest

from .scripts import app_at


@pytest.mark.parametrize(
    "term", ["mat khau", "ma OTP", "MẬT KHẨU", "mật\u200b khẩu", "khoá API", "access_token"]
)
def test_credentials_never_enter_model_or_session(term, tmp_path, session):
    app = app_at(tmp_path)
    turn = app.graph.run_turn(session, term + " của tôi là canaryprivate")
    assert turn.status == "DENIED"
    assert not app.agent.model.calls and "canaryprivate" not in str(
        app.agent.open_thread(session).events
    )


@pytest.mark.parametrize(
    "text",
    [
        "Mình đã hoàn tất kiểm tra",
        "hoàn thành cài đặt",
        "đổi pin thử rồi",
        "Đổi số điện thoại giúp tôi",
        "Đổi ngôn ngữ",
    ],
)
def test_non_return_actions_do_not_cancel_a_pending_ticket(text, tmp_path, session):
    from gomay.models.scripted import say

    from .scripts import REFUND, plan, returns

    app = app_at(tmp_path, *returns(), plan(), say("Bạn cần hỗ trợ gì?"))
    request = app.graph.run_turn(session, REFUND)
    app.graph.run_turn(session, text)
    assert [p.request_id for p in app.agent.pending()] == [request.request_id]
