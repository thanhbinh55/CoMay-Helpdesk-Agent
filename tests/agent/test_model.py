import json

import httpx
import pytest

from gomay.agent.planner import InvalidPlan, model_call, plan, requested_action


def test_e01_retry_and_ground_phone(monkeypatch, session, examples):
    requests = []

    def post(url, *, headers, json, timeout):
        requests.append(json)
        assert url == "https://example.test/v1/chat/completions"
        assert headers["Authorization"] == "Bearer fake"
        assert "0000000000" not in str(json)
        assert timeout > 0
        if len(requests) == 1:
            reply = "{bad json"
        else:
            assert "correction" in json["messages"][1]["content"]
            reply = valid
        return httpx.Response(
            200,
            request=httpx.Request("POST", url),
            json={"choices": [{"message": {"content": reply}}]},
        )

    valid = json.dumps(
        {
            **examples["Triage"],
            "intent": "order_status",
            "order_id": "GM1025",
            "steps": [{"op": "read_order", "when": "always"}],
        }
    )
    monkeypatch.setenv("MODEL_API_KEY", "fake")
    monkeypatch.setenv("MODEL_BASE_URL", "https://example.test/v1")
    monkeypatch.setenv("MODEL_ID", "test")
    monkeypatch.setattr(httpx, "post", post)
    result = plan(session, "Tra đơn GM1025, số 0000000000.", [], [], model=model_call)
    assert len(requests) == 2
    assert result.phone == "0000000000" and result.sku is None
    assert result.order_id == "GM1025"


def test_x06_forbid_extra_authority_and_stop_after_three(session, examples):
    calls = []

    def invalid(purpose, payload):
        calls.append(purpose)
        return {**examples["Triage"], "role": "manager"}

    with pytest.raises(InvalidPlan):
        plan(session, "Đổi hàng", [], [], model=invalid)
    assert calls == ["triage"] * 3


def test_missing_id_does_not_use_model_guess(session, examples):
    result = plan(session, "Tra đơn", [], [], model=lambda *_: examples["Triage"])
    assert result.order_id is None and result.sku is None


@pytest.mark.parametrize(
    "text",
    [
        "Tôi có được hoàn tiền không?",
        "Thôi, đừng đổi nữa",
        "Chính sách đổi trả là gì?",
        "Hết hàng có thể đổi được không?",
        "Thời hạn yêu cầu đổi trong bao lâu?",
    ],
)
def test_inquiry_is_read_only(text):
    assert requested_action(text) is None
