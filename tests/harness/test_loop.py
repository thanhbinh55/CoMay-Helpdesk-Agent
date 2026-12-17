import json
import threading

import pytest

from gomay.harness.abort import AbortSignal
from gomay.harness.guards import Budget, LoopGuard
from gomay.harness.loop import AgentLoop, pending_approvals
from gomay.harness.permission import Access, Outcome, Permissions, Rule, defer
from gomay.harness.plugin import Plugin, Retry, StopReason
from gomay.harness.session import Session, SessionError, SessionStore
from gomay.harness.types import Usage
from gomay.models.base import ModelError
from gomay.models.scripted import ScriptedModel, call, say


def look(item):
    return ("look", {"item": item})


def write(item):
    return ("write", {"item": item})


def results(model, turn):
    return [
        json.loads(m.content.split("\n")[0])
        for m in model.calls[turn]["messages"]
        if m.role == "tool"
    ]


# --- the loop ---


def test_result_is_fed_back_and_the_model_picks_the_next_step(agent):
    def follow_up(messages):
        assert json.loads(messages[-1].content)["count"] == 1
        return call(look("b"))

    result, _, _ = agent([call(look("a")), follow_up, say("xong")])
    assert result.stop.reason is StopReason.COMPLETED and result.answer == "xong"
    assert [c.signature for c in result.calls] == ['{"item": "a"}', '{"item": "b"}']


def test_every_call_gets_a_result_in_order(agent):
    batch = call(look("a"), ("no_such", {}), ("look", "{broken"), look("zzz"), look("b"))
    _, model, session = agent([batch, say("xong")])
    assert [r.get("error") for r in results(model, 1)] == [
        None,
        "unknown_tool",
        "invalid_arguments",
        "not_found",
        None,
    ]
    ids = [m.tool_call_id for m in session.messages if m.role == "tool"]
    assert ids == ["t1", "t2", "t3", "t4", "t5"]


def test_call_ids_stay_unique_across_turns(agent):
    _, _, session = agent([call(look("a")), say("1")])
    agent([call(look("a")), say("2")], session=session)
    ids = [e.data["call_id"] for e in session.of_type("tool.started")]
    assert ids == ["t1", "t2"]


@pytest.mark.parametrize(
    "bad",
    [
        say(""),
        say("dở dang", finish_reason="length"),
        say("hỗ tr<|endoftext|>"),
        say("x", finish_reason="tool_calls"),
    ],
)
def test_unusable_answer_is_asked_again(bad, agent):
    result, model, _ = agent([bad, say("đúng")])
    assert result.answer == "đúng" and len(model.calls) == 2


def test_truncated_call_never_runs(agent, ledger):
    result, model, _ = agent([call(write("a"), finish_reason="length"), say("xong")])
    assert results(model, 1)[0]["error"] == "truncated_call" and ledger.written == []


def test_customer_can_add_a_message_while_the_agent_works(registry):
    loop = None

    def steer_then_call(messages):
        loop.steer("thêm: cả b nữa")
        return call(look("a"))

    model = ScriptedModel([steer_then_call, say("a và b")])
    loop = AgentLoop(model, registry, "s")
    loop.run(Session("t"), "xem a")
    assert model.calls[1]["messages"][-1].content == "thêm: cả b nữa"


def test_message_that_arrives_with_the_answer_is_not_lost(registry):
    loop = None

    def steer_and_answer(messages):
        loop.steer("khoan, đổi ý")
        return say("câu cũ")

    loop = AgentLoop(ScriptedModel([steer_and_answer, say("câu mới")]), registry, "s")
    assert loop.run(Session("t"), "hỏi").answer == "câu mới"


def test_abort_stops_between_steps(registry):
    signal = AbortSignal()

    def abort_then_call(messages):
        signal.abort()
        return call(look("a"))

    model = ScriptedModel([abort_then_call, say("không tới đây")])
    session = Session("t")
    result = AgentLoop(model, registry, "s").run(session, "hỏi", signal=signal)
    assert result.stop.reason is StopReason.INTERRUPTED
    assert all(m.tool_call_id for m in session.messages if m.role == "tool")


@pytest.mark.parametrize("error", [ModelError("auth", "sai khóa"), ValueError("lỗi lạ")])
def test_failures_end_the_turn_with_a_result(error, agent):
    result, _, session = agent([error])
    assert result.stop.reason is StopReason.STUCK
    assert session.events[-1].type == "turn.completed"


# --- stop rules ---


def test_third_identical_call_is_blocked(agent, ledger):
    result, _, session = agent([call(look("a"))], repeat_last=True)
    assert (result.stop.reason, result.stop.code) == (StopReason.LOOP, "repeated_action")
    ran = [e for e in session.of_type("tool.result") if e.data["payload"]["ok"]]
    assert len(ran) == 2


def test_alternating_calls_without_progress_stop(agent):
    turns = [call(look("a")), call(look("b"))] * 4
    result, _, _ = agent(turns, plugins=[LoopGuard(), Budget(max_steps=20)])
    assert result.stop.reason is StopReason.LOOP and result.steps <= 5


def test_guessing_ids_stops_as_stuck(agent):
    turns = [call(look(f"x{i}")) for i in range(9)]
    result, _, _ = agent(turns)
    assert result.stop.reason is StopReason.STUCK and result.steps == 3


def test_steps_run_out_with_one_closing_answer(agent, ledger):
    ledger.stock = {str(i): i for i in range(20)}
    turns = [call(look(str(i))) for i in range(3)] + [say("tổng kết")]
    result, model, _ = agent(turns, plugins=[LoopGuard(), Budget(max_steps=3)])
    assert (result.stop.reason, result.answer) == (StopReason.BUDGET, "tổng kết")
    assert model.calls[-1]["allow_tools"] is False


def test_tool_ceiling_holds_inside_one_step(agent, ledger):
    ledger.stock = {str(i): i for i in range(20)}
    _, model, _ = agent(
        [call(*(look(str(i)) for i in range(6))), say("xong")],
        plugins=[LoopGuard(), Budget(max_tool_calls=4)],
    )
    assert [r.get("error") for r in results(model, 1)] == [None] * 4 + ["tool_budget"] * 2


@pytest.mark.parametrize(
    "budget,code",
    [
        (Budget(max_tokens=300), "tokens"),
        (Budget(max_cost_usd=0.001), "cost"),
        (Budget(max_model_calls=2), "model_calls"),
        (Budget(max_seconds=0), "seconds"),
    ],
)
def test_hard_limits_end_the_turn(budget, code, agent, ledger):
    ledger.stock = {str(i): i for i in range(20)}
    cost = Usage(1, 150, 0, 0, 0.001)
    turns = [call(look(str(i))) for i in range(9)]
    turns = [
        t.__class__(tool_calls=t.tool_calls, finish_reason="tool_calls", usage=cost) for t in turns
    ]
    result, _, _ = agent(turns, plugins=[budget])
    assert (result.stop.reason, result.stop.code) == (StopReason.BUDGET, code)


def test_plugin_can_send_an_answer_back(agent):
    class Picky(Plugin):
        def on_final(self, run, text):
            return Retry("Nói rõ hơn.") if text == "ừ" else None

    result, model, _ = agent([say("ừ"), say("đầy đủ")], plugins=[Picky()])
    assert result.answer == "đầy đủ"
    assert model.calls[1]["messages"][-1].content == "[harness] Nói rõ hơn."


# --- permissions and approval ---


def test_write_without_an_approver_is_refused(agent, ledger):
    _, model, _ = agent([call(write("a")), say("xong")])
    assert results(model, 1)[0]["error"] == "approval_unavailable" and ledger.written == []


@pytest.mark.parametrize(
    "outcome,written",
    [(Outcome.ALLOWED, [("R1", "a")]), (Outcome.REJECTED, []), (Outcome.CANCELLED, [])],
)
def test_immediate_decision(outcome, written, agent, ledger):
    asked = []
    agent([call(write("a")), say("xong")], approver=lambda r: asked.append(r) or outcome)
    assert ledger.written == written
    assert (asked[0].request_id, asked[0].arguments, asked[0].summary) == (
        "R1",
        {"item": "a"},
        "Ghi a",
    )


def test_broken_approval_channel_means_no(agent, ledger):
    def broken(request):
        raise RuntimeError

    agent([call(write("a")), say("xong")], approver=broken)
    assert ledger.written == []


def test_invalid_write_never_reaches_a_person(agent):
    asked = []
    agent([call(write("zzz")), say("xong")], approver=asked.append)
    assert asked == []


def test_deferred_write_survives_a_restart(tmp_path, registry, ledger):
    store = SessionStore(tmp_path)
    loop = AgentLoop(ScriptedModel([call(look("a"), write("a"))]), registry, "s", approver=defer)
    paused = loop.run(store.create("T1"), "ghi a")
    assert (paused.stop.reason, paused.request_id) == (StopReason.WAITING, "R1")
    assert ledger.written == []

    # A new process knows nothing but the file.
    session = store.load("T1")
    assert [p.request.request_id for p in pending_approvals(session)] == ["R1"]
    model = ScriptedModel([say("đã ghi a")])
    fresh = AgentLoop(model, registry, "s", approver=defer)
    result = fresh.resume(session, "R1", Outcome.ALLOWED, actor="M01")
    assert ledger.written == [("R1", "a")] and result.answer == "đã ghi a"
    assert model.calls[0]["messages"][-1].role == "tool"
    with pytest.raises(SessionError):
        fresh.resume(store.load("T1"), "R1", Outcome.ALLOWED, actor="M01")
    assert len(ledger.written) == 1


def test_rejected_and_cancelled_requests_never_run(registry, ledger):
    session = Session("t")
    loop = AgentLoop(
        ScriptedModel([call(write("a")), call(write("b"))]), registry, "s", approver=defer
    )
    loop.run(session, "ghi a")
    denied = loop.resume(session, "R1", Outcome.REJECTED, actor="M01")
    assert denied.stop.reason is StopReason.DENIED and denied.request_id == "R1"
    loop.run(session, "ghi b")
    assert loop.cancel(session, "R2", actor="C01") and not loop.cancel(session, "R2", actor="C01")
    with pytest.raises(SessionError):
        loop.resume(session, "R2", Outcome.ALLOWED, actor="M01")
    assert ledger.written == []


def test_one_request_is_put_up_for_approval_at_a_time(registry, ledger):
    session = Session("t")
    loop = AgentLoop(ScriptedModel([call(write("a"), write("b"))]), registry, "s", approver=defer)
    loop.run(session, "ghi cả hai")
    assert len(pending_approvals(session)) == 1
    assert session.of_type("tool.result")[1].data["payload"]["error"] == "approval_pending"


def test_customer_turn_while_waiting_keeps_a_valid_history(registry):
    session = Session("t")
    model = ScriptedModel([call(write("a")), say("vẫn đang chờ duyệt")])
    loop = AgentLoop(model, registry, "s", approver=defer)
    loop.run(session, "ghi a")
    loop.run(session, "tới đâu rồi?")
    roles = [m.role for m in model.calls[1]["messages"]]
    assert roles == ["user", "assistant", "tool", "assistant", "user"]
    assert len(pending_approvals(session)) == 1


def test_permission_rules(agent, ledger):
    deny = Permissions([Rule("look", Access.DENY)])
    _, model, _ = agent([call(look("a")), say("xong")], permissions=deny)
    assert results(model, 1)[0]["error"] == "forbidden"
    assert [t["function"]["name"] for t in model.calls[0]["tools"]] == ["write"]

    globbed = Permissions([Rule("w*", Access.ALLOW)])
    agent([call(write("a")), say("xong")], permissions=globbed)
    assert ledger.written == [], "a glob must not unlock a write"

    named = Permissions([Rule("write", Access.ALLOW)])
    agent([call(write("a")), say("xong")], permissions=named)
    assert [item for _, item in ledger.written] == ["a"]
    with pytest.raises(ValueError):
        Permissions([Rule("*", Access.ALLOW)])


def test_sessions_run_in_parallel(registry):
    def one(index, out):
        loop = AgentLoop(ScriptedModel([call(look("a")), say(str(index))]), registry, "s")
        out[index] = loop.run(Session(str(index)), "hỏi").answer

    out: dict[int, str] = {}
    threads = [threading.Thread(target=one, args=(i, out)) for i in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert out == {i: str(i) for i in range(8)}


@pytest.mark.parametrize("handoff", [False, True])
def test_budget_closing_answer_must_still_pass_every_check(agent, handoff):
    from gomay.harness.plugin import Stop

    checked = []

    class Reject(Plugin):
        def on_final(self, run, text):
            checked.append(text)
            if handoff:
                return Stop(StopReason.NEEDS_HUMAN, "failed")
            return Retry("sai")

    result, _, _ = agent([call(look("a")), say("unsafe")], plugins=[Budget(max_steps=1), Reject()])
    assert checked == ["unsafe"]
    assert "unsafe" not in result.answer
    assert result.stop.reason is (StopReason.NEEDS_HUMAN if handoff else StopReason.BUDGET)
