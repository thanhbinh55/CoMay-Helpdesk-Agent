from gomay.helpdesk.evaluate import load_cases, run_case
from gomay.models.base import ModelError
from gomay.models.scripted import ScriptedModel


def test_unreachable_model_is_not_counted_as_an_agent_failure():
    case = next(c for c in load_cases() if c["id"] == "E05")
    model = ScriptedModel([ModelError("rate_limit", "x")], repeat_last=True)
    trial = run_case(case, model)
    assert not trial.passed and not trial.valid
    assert trial.failures == ["model không phản hồi (model_rate_limit)"]


def test_in_transit_paraphrases_and_negation():
    from gomay.helpdesk.evaluate import states_in_transit

    for phrase in (
        "đang trong quá trình vận chuyển",
        "đang được giao",
        "đang trên đường",
        "in_transit",
    ):
        assert states_in_transit(f"Đơn GM1025 {phrase}.")
    for phrase in (
        "không còn đang giao",
        "chưa được vận chuyển",
        "phí vận chuyển",
        "nếu đang vận chuyển",
        "sẽ giao hàng",
    ):
        assert not states_in_transit(f"Đơn GM1025 {phrase}.")
