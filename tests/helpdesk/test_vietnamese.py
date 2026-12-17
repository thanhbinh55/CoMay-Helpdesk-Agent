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


@pytest.mark.parametrize(
    "text",
    [
        "Cách hoàn tiền đơn GM1024",
        "Tư vấn hoàn tiền GM1024",
        "Quy trình hoàn đơn GM1024",
        "Bao giờ hoàn tiền cho GM1024",
    ],
)
def test_informal_policy_query_cannot_be_upgraded_to_a_write(tmp_path, session, text):
    from gomay.models.scripted import say

    from .scripts import returns

    app = app_at(tmp_path, *returns(), say("Mình cần xác minh thêm."))
    app.graph.run_turn(session, text)
    assert not app.agent.pending()
    assert not app.shop.snapshot()["operations"]


def test_cancellation_for_another_order_cannot_remove_current_request(tmp_path, session):
    from gomay.models.scripted import say

    from .scripts import REFUND, plan, returns

    app = app_at(tmp_path, *returns(), plan(), say("Mình chưa xác định được phiếu."))
    request = app.graph.run_turn(session, REFUND)
    app.graph.run_turn(session, "Hủy yêu cầu của GM1026")
    assert [p.request_id for p in app.agent.pending()] == [request.request_id]


def test_model_must_not_select_one_of_multiple_orders_for_refund(tmp_path, session):
    from gomay.models.scripted import say

    from .scripts import returns

    app = app_at(tmp_path, *returns(), say("Bạn chọn đơn nào?"))
    app.graph.run_turn(session, "Hoàn tiền GM1024 hoặc GM1026 giúp tôi")
    assert not app.agent.pending()
    assert any(e.details.get("reason") == "ambiguous_order" for e in app.agent.events.events)


@pytest.mark.parametrize(
    "text", ["Hủy phiếu R25", "Hủy yêu cầu R24 và R25", "Hoàn tiền GM1024 hoặc GM1026 giúp tôi"]
)
def test_ambiguous_replacement_or_wrong_id_preserves_the_existing_request(tmp_path, session, text):
    from gomay.models.scripted import say

    from .scripts import REFUND, app_at, plan, returns

    app = app_at(tmp_path, *returns(), plan(), say("Bạn chọn phiếu nào?"))
    first = app.graph.run_turn(session, REFUND)
    app.graph.run_turn(session, text)
    assert [p.request_id for p in app.agent.pending()] == [first.request_id]


def test_short_reference_can_cancel_its_own_proposal(tmp_path, session):
    from gomay.models.scripted import say

    from .scripts import REFUND, plan, returns

    app = app_at(tmp_path, *returns(), plan(), say("Đã hủy yêu cầu."))
    first = app.graph.run_turn(session, REFUND)
    app.graph.run_turn(session, f"Hủy {first.request_id}")
    assert not app.agent.pending()
    assert not app.shop.snapshot()["operations"]


@pytest.mark.parametrize(
    "message",
    [
        "thời hạn đổi trả",
        "phí đổi hàng",
        "quy định đổi hàng",
        "Kết quả hoàn tiền",
        "xem tình trạng hoàn tiền",
    ],
)
def test_status_and_policy_noun_phrases_are_not_imperatives(message):
    from gomay.helpdesk.policy import requested_writes

    assert not requested_writes(message)
