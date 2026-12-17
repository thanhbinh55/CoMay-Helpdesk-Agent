import pytest

from gomay.helpdesk.offline import classify_sample


@pytest.mark.parametrize(
    "message", ["Đơn GM1025 vận chuyển tới đâu rồi?", "Tình trạng vận chuyển GM1025"]
)
def test_shipping_status_not_confused_with_shipping_policy(message):
    assert classify_sample(message).intent == "order_status"
    assert classify_sample("Chính sách vận chuyển").intent == "policy"
