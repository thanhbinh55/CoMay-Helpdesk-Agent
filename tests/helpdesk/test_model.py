import pytest
from pydantic import BaseModel

from gomay.harness.types import Message
from gomay.helpdesk.evaluate import FaultyModel
from gomay.models.base import ModelError
from gomay.models.scripted import ScriptedModel, call, say
from gomay.models.structured import InvalidOutput, ModelCall, complete_json


class Answer(BaseModel):
    count: int


@pytest.mark.parametrize(
    "reply,kind",
    [
        (say("no JSON"), "bad_output"),
        (say('[{"count":1}]'), "bad_output"),
        (say('{"count":1}', finish_reason="length"), "bad_output"),
        (call(("check_stock", {"sku": "KB68"})), "bad_output"),
        (ModelError("timeout", "not public"), "timeout"),
    ],
)
def test_model_call_records_failure_without_repeating_or_inventing_a_value(reply, kind):
    log = []
    model = ScriptedModel([reply])
    with pytest.raises(RuntimeError, match="helper: " + kind):
        ModelCall(model, record=lambda **event: log.append(event))("helper", {"data": {}})
    assert len(log) == len(model.calls) == 1
    assert log[0]["error"] == kind and log[0]["ok"] is False
    assert ("usage" in log[0]) == (kind == "bad_output")


def test_json_retries_reject_incomplete_reply_even_when_it_parses():
    prompt = [Message("user", "tìm số lượng")]
    replies = []
    model = ScriptedModel(
        [say('{"count":12}', finish_reason="length"), say("{}"), say('{"count":3}')]
    )
    answer = complete_json(model, "s", prompt, Answer, on_reply=lambda r, p: replies.append(p))
    assert answer.count == 3
    assert len(prompt) == 1 and [len(c["messages"]) for c in model.calls] == [1, 3, 5]
    assert len(replies) == 3 and all(replies[:2]) and replies[2] is None
    model = ScriptedModel([say("bad")], repeat_last=True)
    with pytest.raises(InvalidOutput):
        complete_json(model, "s", prompt, Answer, retries=1)
    assert len(model.calls) == 2


def test_faulty_model_changes_one_answer_only_and_only_the_target_duration():
    model = FaultyModel(
        ScriptedModel([say("17 ngày"), say("7 ngày")], repeat_last=True), "draft_wrong_30_days"
    )
    assert model.complete("s", [], tools=[{}]).text == "17 ngày"
    assert model.complete("s", [], tools=[]).text == "7 ngày"
    assert model.complete("s", [], tools=[{}]).text == "30 ngày"
    assert model.complete("s", [], tools=[{}]).text == "7 ngày"
    assert model.used == 1
