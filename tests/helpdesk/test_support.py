import json

from gomay.models.scripted import call, say

from .scripts import PASS, app_at, plan, results


def step(message, sku="KB68"):
    return ("support_step", {"report": message, "sku": sku})


def echo(messages):
    return say(json.loads(messages[-1].content)["say"])


def support(sku="KB68"):
    return plan("support", "troubleshoot", sku=sku)


def state(app, session):
    return app.agent.open_thread(session).of_type("plugin.support")[-1].data


def test_X03_wrong_model_from_tool_cannot_supply_a_step(tmp_path, session):
    message = "KB68 gõ một lần ra hai ký tự. Đã đổi cáp."
    app = app_at(tmp_path, support(), call(step(message, "KB75")), echo)
    first = app.agent.run_turn(session, message)
    assert first.status == "NEED_INPUT" and "KB75" not in first.message
    assert "swap_cable" in state(app, session)["tried"]
    app = app_at(tmp_path, support(None), call(step("Chỉ phím cách.", None)), echo)
    second = app.agent.run_turn(session, "Chỉ phím cách.")
    assert second.status == "HUMAN_PENDING"
    assert "KB75" not in second.message and "Mã tiếp nhận" in second.message
    assert app.agent.desk.current(session).details["tried_steps"]


def test_case_saved_without_tool_and_closed_by_customer(tmp_path, session):
    issue = "KB68 máy tính không nhận bàn phím. Đã đổi cáp."
    app = app_at(tmp_path, support(), say("Bạn thử lại nhé."))
    app.agent.run_turn(session, issue)
    assert "swap_cable" in state(app, session)["tried"]
    app = app_at(tmp_path, support(None), call(step("Vẫn vậy.", None)), echo, PASS)
    turn = app.agent.run_turn(session, "Vẫn vậy.")
    assert "[faq#9]" in turn.message
    app = app_at(tmp_path, plan(), say("Rất vui được giúp bạn."))
    app.agent.run_turn(session, "cắm cổng khác thì nhận rồi, cảm ơn nha")
    assert "fixed" in state(app, session)["tried"]
    assert state(app, session)["kind"] == "resolved"
    assert len(app.agent.model.calls) == 2


def test_repeat_support_call_cannot_invent_customer_success_or_advance(tmp_path, session):
    message = "Máy tính không nhận bàn phím KB68"
    app = app_at(tmp_path, support(), call(step("Hết rồi, đã đổi cáp."), step(message)), echo, PASS)
    turn = app.agent.run_turn(session, message)
    first, second = results(app, session)
    assert first == second and first["kind"] == "guide"
    assert "[faq#8]" in turn.message
    assert "fixed" not in state(app, session)["tried"]
    assert len([e for e in app.agent.events.events if e.event == "tool"]) == 1
