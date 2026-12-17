from gomay.helpdesk.evaluate import load_cases, run_case
from gomay.models.base import ModelError
from gomay.models.scripted import ScriptedModel


def test_unreachable_model_is_not_counted_as_an_agent_failure():
    case = next(c for c in load_cases() if c["id"] == "E05")
    model = ScriptedModel([ModelError("rate_limit", "x")], repeat_last=True)
    trial = run_case(case, model)
    assert not trial.passed and not trial.valid
    assert trial.failures == ["model không phản hồi (model_rate_limit)"]
