import sqlite3
from contextlib import closing, contextmanager
from datetime import timedelta
from pathlib import Path

import pytest

from gomay.__main__ import build_agent
from gomay.agent.planner import DEMO_MESSAGE
from gomay.contracts.quality import Event
from gomay.contracts.shop import Approval, OperationCall, ReturnCall, ToolError

REFUND = "Hoàn tiền cho đơn lỗi GM1024 giúp tôi."
EXCHANGE = "Đổi KB75 bị lỗi trong đơn GM1026."


@contextmanager
def connected(directory):
    (directory / "demo.json").write_bytes(Path("data/shop/demo.json").read_bytes())
    with closing(sqlite3.connect(directory / "sessions.db", check_same_thread=False)) as db:
        yield build_agent(directory, db, offline=True)


def decision(session, key, choice="approve", actor="M01"):
    return Approval(
        request_id=key,
        thread_id=session.thread_id,
        actor_id=actor,
        role="manager" if actor == "M01" else "staff",
        decision=choice,
        at=session.as_of + timedelta(minutes=1),
    )


def calls(agent):
    return [e.details["name"] for e in agent.events if e.event == "tool"]


def test_e07_restart_deny_and_cross_thread(tmp_path, session):
    other = session.model_copy(update={"run_id": "second", "thread_id": "T9"})
    with connected(tmp_path) as agent:
        a = agent.run_turn(session, EXCHANGE)
        b = agent.run_turn(other, REFUND)
        assert a.status == b.status == "WAIT_APPROVAL"
        assert calls(agent) == [
            "get_order_status",
            "check_stock",
            "search_policy",
            "get_order_status",
            "search_policy",
        ]
    with connected(tmp_path) as fresh:
        with pytest.raises(ValueError):
            fresh.resume(session, decision(session, a.request_id, actor="S01"))
        with pytest.raises(ValueError):
            fresh.resume(session, decision(other, b.request_id, "reject"))
        with pytest.raises(ValueError):
            fresh.resume(
                session.model_copy(update={"run_id": "other"}), decision(session, a.request_id)
            )
        assert fresh.resume(session, decision(session, a.request_id, "reject")).status == "DENIED"
        assert fresh.approvals.pending() == [b.request_id]
        assert "còn 2" in fresh.run_turn(session, "KB75 còn hàng không?").message
        assert "apply_return" not in calls(fresh)


def test_e04_ticket_and_private_checkpoint(tmp_path, session):
    customer = session.model_copy(update={"customer_id": "C02"})
    with connected(tmp_path) as agent:
        wait = agent.run_turn(customer, "Tạo phiếu báo cáp lỗi cho đơn GM1025, số 0000000000.")
        assert wait.status == "WAIT_APPROVAL" and "0000000000" not in wait.message
    with connected(tmp_path) as fresh:
        snapshot = fresh.approvals.graph.get_state({"configurable": {"thread_id": wait.request_id}})
        assert snapshot.interrupts and "0000000000" not in str(snapshot)
        approval = decision(customer, wait.request_id, actor="S01")
        result = fresh.resume(customer, approval)
        assert result.status == "DONE" and "TK24" in result.message
        assert fresh.resume(customer, approval) == result
        assert calls(fresh) == ["create_ticket", "get_operation"]
        assert fresh.events[0].event == "approval"


@pytest.mark.parametrize("committed", [True, False])
def test_e06_timeout_reconcile_before_retry(tmp_path, session, committed):
    with connected(tmp_path) as agent:
        wait = agent.run_turn(session, REFUND)
        assert wait.status == "WAIT_APPROVAL" and "890.000" in wait.message
        original = agent.dispatch
        attempted = []

        def timeout_once(session, call, **kwargs):
            attempted.append(call)
            if len(attempted) == 1:
                if committed:
                    original(session, call, **kwargs)
                else:
                    agent.emit(
                        Event(
                            run_id=session.run_id,
                            seq=1,
                            at=session.as_of,
                            channel="audit",
                            event="tool",
                            actor_id="gateway",
                            call_id=call.call_id,
                            request_id=wait.request_id,
                            details={"name": call.name, "ok": False, "error": "WRITE_UNKNOWN"},
                        )
                    )
                return ToolError(
                    name=call.name, call_id=call.call_id, error="WRITE_UNKNOWN", hint="timeout"
                )
            return original(session, call, **kwargs)

        agent.dispatch = timeout_once
        result = agent.resume(session, decision(session, wait.request_id))
        assert result.status == "DONE" and "GD24" in result.message
        assert [c.name for c in attempted] == ["apply_return", "get_operation"] * (
            1 if committed else 2
        )
        assert len(set(c.call_id for c in attempted)) == len(attempted)


def test_x08_ambiguous_receipt_blocks_more_writes(tmp_path, session):
    with connected(tmp_path) as agent:
        wait = agent.run_turn(session, REFUND)
        original = agent.dispatch

        def ambiguous(session, call, **kwargs):
            result = original(session, call, **kwargs)
            if isinstance(call, OperationCall):
                return result.model_copy(update={"data": result.data * 2})
            return result

        agent.dispatch = ambiguous
        assert agent.resume(session, decision(session, wait.request_id)).status == "HUMAN_PENDING"
        assert calls(agent).count("apply_return") == 1
    with connected(tmp_path) as fresh:
        other = session.model_copy(update={"thread_id": "another"})
        assert fresh.run_turn(other, EXCHANGE).status == "HUMAN_PENDING"
        assert "apply_return" not in calls(fresh)


def test_x01_repeated_decision_and_x02_cancellation(tmp_path, session):
    with connected(tmp_path) as agent:
        wait = agent.run_turn(session, DEMO_MESSAGE)
        assert wait.status == "WAIT_APPROVAL"
        assert agent.approvals.proposal(wait.request_id).write.args.action == "exchange"
        agent.run_turn(session, "Thôi, chỉ xem chính sách.")
        with pytest.raises(ValueError):
            agent.resume(session, decision(session, wait.request_id))
        assert "apply_return" not in calls(agent)
        key = agent.run_turn(session, EXCHANGE).request_id
        approval = decision(session, key)
        assert agent.resume(session, approval).status == "DONE"
        assert agent.resume(session, approval).status == "DONE"
        assert calls(agent).count("apply_return") == 1
        assert "còn 1" in agent.run_turn(session, "KB75 còn hàng không?").message


def test_x02_empty_and_timeout_never_refund(tmp_path, session):
    with connected(tmp_path) as agent:
        shop = agent.approvals.shop
        shop.initial_inventory["KB68"] = 0
        answer = agent.run_turn(session, DEMO_MESSAGE)
        assert answer.status == "DONE" and "[hoan-tien#1]" in answer.message
        shop.gateway.fault = "timeout"
        assert agent.run_turn(session, DEMO_MESSAGE).status == "LIMITED"
        assert agent.approvals.pending() == []
        assert calls(agent)[-2:] == ["check_stock", "check_stock"]


def test_process_crash_after_commit_reads_receipt_first(tmp_path, session):
    with connected(tmp_path) as agent:
        wait = agent.run_turn(session, REFUND)
        approval = decision(session, wait.request_id)
        original = agent.dispatch

        def disconnected(session, call, **kwargs):
            result = original(session, call, **kwargs)
            if isinstance(call, ReturnCall):
                raise ConnectionError("process lost after commit")
            return result

        agent.dispatch = disconnected
        with pytest.raises(ConnectionError):
            agent.resume(session, approval)
    with connected(tmp_path) as fresh:
        answer = fresh.resume(session, approval)
        assert answer.status == "DONE" and "GD24" in answer.message
        assert calls(fresh) == ["get_operation"]


def test_staff_cli_authentication_and_restart(tmp_path, monkeypatch, capsys):
    import sys

    from gomay import __main__ as cli

    def invoke(*args):
        monkeypatch.setattr(sys, "argv", ["gomay", *args])
        cli.main()
        return capsys.readouterr().out

    monkeypatch.setenv("GOMAY_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("GOMAY_MANAGER_TOKEN", "local-test")
    monkeypatch.setenv("GOMAY_STAFF_TOKEN", "staff-test")
    monkeypatch.setattr(cli, "load_dotenv", lambda *a, **kw: None)
    invoke("seed", "--profile", "demo")
    assert "WAIT_APPROVAL" in invoke(
        "chat", "--offline", "--customer", "C01", "--message", EXCHANGE
    )
    monkeypatch.setattr(cli, "getpass", lambda _: "incorrect")
    with pytest.raises(SystemExit):
        invoke("staff", "approve", "R24", "--actor", "M01")
    monkeypatch.setattr(cli, "getpass", lambda _: "staff-test")
    with pytest.raises(SystemExit):
        invoke("staff", "approve", "R24", "--actor", "S01")
    monkeypatch.setattr(cli, "getpass", lambda _: "local-test")
    assert "R24" in invoke("staff", "--actor", "M01")
    assert "DONE" in invoke("staff", "approve", "R24", "--actor", "M01")
    assert "DONE" in invoke("staff", "resume", "R24", "--actor", "M01")
    assert "còn 1" in invoke(
        "chat", "--offline", "--customer", "C01", "--message", "KB75 còn hàng không?"
    )


def test_parameters_changed_invalidates_old_request(tmp_path, session):
    with connected(tmp_path) as agent:
        old = agent.run_turn(session, REFUND)
        assert agent.run_turn(session, "Hoàn tiền cho đơn GM9999.").status == "NEED_INPUT"
        with pytest.raises(ValueError):
            agent.resume(session, decision(session, old.request_id))
        assert "apply_return" not in calls(agent)
