"""Regression tests for the conversation and approval boundaries shared by both CLIs."""

import json
import sys

import pytest

from gomay import __main__ as root
from gomay.agent.planner import DEMO_MESSAGE, InvalidPlan
from gomay.agent.planner import plan as classify
from gomay.helpdesk import cli
from gomay.helpdesk.shop.business import Refused
from gomay.models.scripted import call, say

from .scripts import (
    EXCHANGE,
    ORDER,
    PASS,
    POLICY,
    REFUND,
    app_at,
    approval,
    plan,
    returns,
    search,
    stock,
)


def test_customer_text_never_enters_checkpoints_even_during_pause(tmp_path, session):
    app = app_at(tmp_path, *returns())
    phone = "0901234567"
    turn = app.graph.run_turn(session, f"{REFUND} Số {phone}. customer-canary")
    assert app.agent.last_phone == phone and turn.status == "WAIT_APPROVAL"
    config = app.graph._config(session, turn.request_id)
    checkpoint = app.graph.graph.get_state(config)
    assert checkpoint.interrupts and set(checkpoint.values) == {"request_id", "fingerprint"}
    for path in tmp_path.glob("graph.db*"):
        assert phone.encode() not in path.read_bytes()
        assert b"customer-canary" not in path.read_bytes()
    assert phone not in str(app.agent.model.calls)
    assert phone not in str(app.agent.open_thread(session).events)


def test_customer_credentials_are_not_logged_or_forwarded(tmp_path, session):
    app = app_at(tmp_path, plan(), say("Xin chào"))
    assert app.graph.run_turn(session, "Mật khẩu của tôi là canary-password").status == "DENIED"
    assert not app.agent.model.calls
    app.graph.run_turn(session, "Chào bạn")
    assert "canary-password" not in str(app.agent.model.calls)
    assert "canary-password" not in str(app.agent.open_thread(session).events)


def test_refused_then_cross_session_resume_leaves_both_pending(tmp_path, session):
    other = session.model_copy(update={"thread_id": "T2", "run_id": "other"})
    app = app_at(tmp_path, *returns(), *returns("exchange"))
    first = app.graph.run_turn(session, REFUND).request_id
    second = app.graph.run_turn(other, EXCHANGE).request_id
    manager = approval(session, first)
    for invalid in [
        manager.model_copy(update={"role": "staff", "actor_id": "S01"}),
        manager.model_copy(update={"actor_id": "S01"}),
        approval(other, second),
        approval(session, second),
    ]:
        with pytest.raises(Refused):
            app.graph.resume(session, invalid)
    assert {p.request_id for p in app.agent.pending()} == {first, second}
    assert not app.shop.snapshot()["operations"]
    assert app.graph.resume(session, approval(session, first, "reject")).status == "DENIED"
    assert [p.request_id for p in app.agent.pending()] == [second]


def test_interrupted_execute_refuses_replacement_and_recovers_once(tmp_path, session, monkeypatch):
    app = app_at(tmp_path, *returns())
    wait = app.graph.run_turn(session, REFUND)
    choice = approval(session, wait.request_id)

    def cut(*_):
        raise ConnectionError("process stopped")

    monkeypatch.setattr(app.agent, "resume", cut)
    with pytest.raises(ConnectionError):
        app.graph.resume(session, choice)
    fresh = app_at(tmp_path, say("Đã hoàn 890.000 đ, mã GD24."), PASS)
    assert fresh.graph.interrupted()[wait.request_id][1] == choice
    with pytest.raises(Refused):
        fresh.graph.resume(session, approval(session, wait.request_id, "reject"))
    assert not fresh.shop.snapshot()["operations"]
    result = fresh.graph.resume(session, choice)
    assert result.status == "DONE" and fresh.graph.resume(session, choice) == result
    assert len(fresh.shop.snapshot()["operations"]) == 1
    assert not fresh.graph.interrupted()


@pytest.mark.parametrize(
    "question",
    [
        "Tôi có được hoàn tiền không?",
        "Nếu hủy yêu cầu thì mình có được hoàn tiền không?",
        "Mình muốn biết điều kiện hoàn tiền.",
    ],
)
def test_exchange_survives_refund_question_and_quotes_current_policy(tmp_path, session, question):
    app = app_at(
        tmp_path,
        *returns("exchange"),
        plan("policy", "explain_refund"),
        say("Bạn muốn lập yêu cầu không?"),
        PASS,
    )
    wait = app.graph.run_turn(session, EXCHANGE)
    later = session.model_copy(update={"run_id": "later"})
    answer = app.graph.run_turn(later, question)
    assert (
        answer.status == "DONE" and "GM1026" in answer.message and wait.request_id in answer.message
    )
    assert "đủ điều kiện" in answer.message and "[hoan-tien#1]" in answer.message
    assert "quản lý duyệt" in answer.message
    reads = [
        e.details["name"]
        for e in app.agent.events.events
        if e.run_id == "later" and e.event == "tool"
    ]
    assert sorted(reads) == ["get_order_status", "search_policy"]
    assert [p.write.args.action for p in app.agent.pending()] == ["exchange"]
    assert not app.shop.snapshot()["operations"]


def test_missing_order_read_is_recovered_before_verification(tmp_path, session):
    app = app_at(
        tmp_path,
        plan("order_status", "read_order", "GM1025"),
        say("GM1025 đang đóng gói, dự kiến giao ngày 19/12."),
        say(ORDER),
        PASS,
    )
    customer = session.model_copy(update={"customer_id": "C02"})
    turn = app.graph.run_turn(customer, "Xem trạng thái đơn GM1025.")
    assert turn.status == "DONE" and turn.message == ORDER
    assert [e.details["name"] for e in app.agent.events.events if e.event == "tool"] == [
        "get_order_status"
    ]


def test_revision_cannot_dispatch_new_tools(tmp_path, session):
    app = app_at(
        tmp_path,
        plan("policy", "explain_policy"),
        call(search()),
        say(POLICY.replace("7 ngày", "30 ngày")),
        call(stock("KB75")),
        say(POLICY),
        PASS,
    )
    turn = app.graph.run_turn(session, "Đổi hàng trong bao lâu?")
    assert "30 ngày" not in turn.message
    assert app.agent.model.calls[3]["allow_tools"] is False
    assert [e.details["name"] for e in app.agent.events.events if e.event == "tool"] == [
        "search_policy"
    ]


def test_helpdesk_and_root_cli_share_state_and_require_actor_password(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.setattr(cli, "load_env", lambda: None)
    monkeypatch.setenv("GOMAY_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("GOMAY_MANAGER_TOKEN", "manager-local")
    monkeypatch.delenv("GOMAY_S02_TOKEN", raising=False)
    monkeypatch.setattr(cli, "getpass", lambda _: "wrong")
    at = ["--as-of", "2026-12-17T09:00"]
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "gomay",
            *at,
            "chat",
            "--customer",
            "C01",
            "--offline",
            "--steps",
            "--message",
            DEMO_MESSAGE,
        ],
    )
    with pytest.raises(SystemExit) as end:
        root.main()
    assert end.value.code == 0
    output = capsys.readouterr()
    assert "get_order_status" in output.err and "chưa ghi" in output.err
    turn = json.loads(output.out)
    assert turn["status"] == "WAIT_APPROVAL"
    assert cli.main([*at, "seed", "--profile", "demo"]) == 0
    assert cli.main([*at, "staff", "list", "--actor", "S02", "--offline"]) == 2
    cmd = [*at, "staff", "approve", turn["request_id"], "--actor", "M01", "--offline"]
    assert cli.main(cmd) == 2
    assert "GD24" not in capsys.readouterr().out
    monkeypatch.setattr(cli, "getpass", lambda _: "manager-local")
    assert cli.main(cmd) == 0
    assert "GD24" in capsys.readouterr().out


def test_v1_planner_retries_and_redacts_phone(session, examples):
    seen = []

    def respond(purpose, payload):
        assert "0000000000" not in str(payload)
        seen.append(purpose)
        return {} if len(seen) == 1 else examples["Triage"]

    task = classify(session, "Tra đơn GM1024 số 0000000000", [], [], model=respond)
    assert task.phone == "0000000000" and task.sku is None and seen == ["triage", "triage"]
    with pytest.raises(InvalidPlan):
        classify(session, "Tra đơn", [], [], model=lambda *_: {})


def test_customer_phone_in_validated_triage_is_local_only(tmp_path, session, monkeypatch):
    from gomay.helpdesk.triage import TriagePlugin

    app = app_at(tmp_path, plan("order_status", "read_order", "GM1024"), say("Xin chào"))
    local = []
    original = TriagePlugin.on_message

    def capture(self, run, text):
        result = original(self, run, text)
        local.append(run.host.triage.model_dump(mode="json"))
        return result

    monkeypatch.setattr(TriagePlugin, "on_message", capture)
    try:
        app.graph.run_turn(session, "Tra đơn GM1024, số 0000000000")
        assert local[0]["order_id"] == "GM1024" and local[0]["phone"] == "0000000000"
        assert "0000000000" not in str(app.agent.model.calls)
        assert all("0000000000" not in file.read_text() for file in tmp_path.rglob("*.jsonl"))
    finally:
        app.close()
