import pytest
from pydantic import ValidationError

from gomay.agent.planner import DEMO_MESSAGE, plan
from gomay.contracts.agent import Triage


def test_x02_conditional_intent(session, examples):
    triage = plan(session, DEMO_MESSAGE, [], [])
    assert triage.model_dump() == examples["Triage"]
    assert [s.op for s in triage.steps] == ["exchange", "explain_refund"]


def test_phone_preserves_leading_zero(examples):
    data = {**examples["Triage"], "phone": "0000000000"}
    assert Triage.model_validate(data).phone == "0000000000"
    with pytest.raises(ValidationError):
        Triage.model_validate({**data, "phone": 0})
