import json

import pytest

from gomay.agent.planner import InvalidPlan, model_call, plan, requested_action
from gomay.models.scripted import ScriptedModel, say


def test_e01_retry_and_ground_phone(monkeypatch, session, examples):
    valid = json.dumps(
        {
            **examples["Triage"],
            "intent": "order_status",
            "order_id": "GM1025",
            "steps": [{"op": "read_order", "when": "always"}],
        }
    )
    model = ScriptedModel([say("{bad json"), say(valid)])
    monkeypatch.setattr("gomay.agent.planner.model_from_env", lambda: model)
    result = plan(session, "Tra đơn GM1025, số 0000000000.", [], [], model=model_call)
    assert len(model.calls) == 2
    assert "correction" in str(model.calls[1])
    assert "0000000000" not in str(model.calls)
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
