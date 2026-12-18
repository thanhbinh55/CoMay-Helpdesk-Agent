import pytest

from gomay.helpdesk.offline import classify_sample


@pytest.mark.parametrize(
    "message", ["Đơn GM1025 vận chuyển tới đâu rồi?", "Tình trạng vận chuyển GM1025"]
)
def test_shipping_status_not_confused_with_shipping_policy(message):
    assert classify_sample(message).intent == "order_status"
    assert classify_sample("Chính sách vận chuyển").intent == "policy"


def test_offline_multiple_orders_prompt_for_one_before_any_lookup(tmp_path, session):
    from gomay.helpdesk.app import build_app
    from gomay.helpdesk.offline import OfflineModel

    app = build_app(OfflineModel(), home=tmp_path)
    result = app.graph.run_turn(session, "Hoàn tiền GM1024 hay GM1026 giúp tôi")
    assert result.status == "NEED_INPUT" and "đơn nào" in result.message
    assert not any(e.event == "tool" for e in app.agent.events.events)
    assert not app.agent.pending()


def test_greeting_thanks_and_off_topic_do_not_query_last_order(tmp_path, session):
    from gomay.helpdesk.app import build_app
    from gomay.helpdesk.offline import OfflineModel

    app = build_app(OfflineModel(), home=tmp_path)
    replies = [
        app.graph.run_turn(session, msg).message for msg in ("hi", "cảm ơn", "tôi muốn ôm bạn")
    ]
    assert len(set(replies)) == 3
    assert not any(e.event == "tool" for e in app.agent.events.events)


def test_offline_symptom_with_sku_calls_support_instead_of_inventory(tmp_path, session):
    from gomay.helpdesk.app import build_app
    from gomay.helpdesk.offline import OfflineModel

    app = build_app(OfflineModel(), home=tmp_path)
    try:
        turn = app.graph.run_turn(session, "Bàn phím KB68 bị gõ đúp, làm sao xử lý?")
        assert turn.status == "NEED_INPUT" and "phím" in turn.message
        calls = [
            e.details["name"]
            for e in app.agent.events.events
            if e.channel == "audit" and e.event == "agent_tool"
        ]
        assert "support_step" in calls and "check_stock" not in calls
        assert classify_sample("KB68 còn hàng không?").intent == "stock"
    finally:
        app.close()
