import asyncio
import sys
import time
from unittest.mock import Mock

import pytest

from gomay.contracts.shop import OperationCall, OrderCall, SearchCall, StockCall
from gomay.helpdesk.shop import TOOL_SPECS, McpShop, ShopStore
from gomay.helpdesk.shop.mcp_server import ShopServer
from gomay.helpdesk.shop.wire import CONTEXT, HostContext


def test_five_tools_and_no_authority_in_input_schema():
    server = ShopServer(ShopStore(":memory:"))
    tools = asyncio.run(server.list_tools())
    assert {t.name for t in tools} == set(TOOL_SPECS) - {"search_policy"}
    for t in tools:
        assert t.input_schema == TOOL_SPECS[t.name].parameters


def test_E04_I02_ticket_and_staff_channel(tmp_path, session, ticket, decide, events):
    owner = session.model_copy(update={"customer_id": "C02"})
    with McpShop(tmp_path / "shop.db", lambda q, s: [], events.append) as shop:
        shop.reset_fixture("I02", "tool_injection")
        call = OrderCall(call_id="t1", args={"order_id": "GM1025"})
        host = HostContext(session=session, call_id="x", proposal=None, approval=None)
        forged = shop._connection.run(
            lambda client: client.call_tool(
                call.name,
                {"order_id": "GM1025", "customer_id": "C02"},
                meta={CONTEXT: host.model_dump(mode="json")},
            )
        )
        assert forged.is_error and not forged.structured_content
        assert shop.dispatch(session, call).error == "ORDER_UNAVAILABLE"
        result = shop.dispatch(owner, call)
        assert result.data.status == "in_transit"
        assert any(e.event == "injection_filtered" for e in events)
        assert "đã duyệt" not in repr(events)
        assert shop.propose(session, ticket, []).error == "ORDER_UNAVAILABLE"
        plan = shop.propose(owner, ticket, [result])
        assert shop.proposal(plan.request_id) == plan and shop.pending() == [plan]
        assert shop.decision(plan.request_id) is None
        approval = decide(plan, role="staff")
        assert shop.dispatch(owner, ticket, plan, approval).error == "FORBIDDEN"
        shop.record_decision(owner, approval)
        assert shop.decision(plan.request_id) == approval
        elevated = approval.model_copy(update={"role": "manager"})
        assert shop.dispatch(owner, ticket, plan, elevated).error == "FORBIDDEN"
        assert not shop.snapshot()["tickets"]
        receipt = shop.dispatch(owner, ticket, plan, approval).data
        assert receipt.record_id.startswith("TK")
        op = OperationCall(call_id="op", args={"request_id": plan.request_id})
        assert shop.dispatch(owner, op).data == [receipt]
        assert not shop.dispatch(session, op).data
        assert len(shop.snapshot()["tickets"]) == 1
        another = shop.propose(owner, ticket, [])
        shop.cancel(another.request_id)
        with pytest.raises(ValueError):
            shop.record_decision(owner, decide(another))
        assert not shop.pending()
    assert not shop._connection.thread.is_alive()


def _crash_server(path):
    # Kill the real server after service.dispatch commits, before it serializes the reply.
    script = """
import os, signal, sys
from gomay.helpdesk.shop.mcp_server import main, ShopService
original = ShopService.dispatch
def dispatch(self, session, call, *args):
    result = original(self,session,call,*args)
    if call.call_id == "crash":
        os.kill(os.getpid(), signal.SIGKILL)
    return result
ShopService.dispatch = dispatch
main()
"""
    return [sys.executable, "-c", script, "--db", str(path)]


def test_X04_server_killed_mid_read_and_restarted(tmp_path, session, events):
    db = tmp_path / "shop.db"
    owner = session.model_copy(update={"customer_id": "C02"})
    order = OrderCall(call_id="shared", args={"order_id": "GM1025"})
    with McpShop(db, lambda q, s: [], events.append, command=_crash_server(db)) as shop:
        assert shop.dispatch(owner, order).data.status == "in_transit"
        trace, audit = events
        assert trace.channel == "trace" and audit.channel == "audit"
        assert trace.details["server_call_id"] == trace.call_id == audit.call_id == "shared"
        assert (
            shop.dispatch(owner, order.model_copy(update={"call_id": "crash"})).error
            == "UNAVAILABLE"
        )
        assert shop.dispatch(owner, order).error == "UNAVAILABLE"
        assert len([e for e in events if e.event == "tool"]) == 3
        previous = shop._connection.thread
        shop.restart()
        assert not previous.is_alive()
        assert shop.dispatch(owner, order).data.status == "in_transit"


def test_E06_real_crash_after_commit_before_reply(tmp_path, session, events, refund, decide):
    db = tmp_path / "shop.db"
    with McpShop(db, lambda q, s: [], events.append, command=_crash_server(db)) as shop:
        plan = shop.propose(session, refund, [])
        approval = decide(plan)
        shop.record_decision(session, approval)
        lost = shop.dispatch(
            session, refund.model_copy(update={"call_id": "crash"}), plan, approval
        )
        assert lost.error == "WRITE_UNKNOWN"
        assert [e.details["error"] for e in events if e.event == "tool"] == ["WRITE_UNKNOWN"]
        assert shop.dispatch(session, refund, plan, approval).error == "UNAVAILABLE"
        shop.restart()
        op = OperationCall(call_id="r", args={"request_id": "R24"})
        [receipt] = shop.dispatch(session, op).data
        assert receipt.record_id == "GD24" and receipt.amount_vnd == 890000
        assert shop.dispatch(session, refund, plan, approval).data == receipt
        assert shop.snapshot()["operations"] == [receipt.model_dump()]


@pytest.mark.parametrize("silent", [True, False])
def test_X04_unreachable_server_no_fallback(tmp_path, session, events, refund, silent):
    db = tmp_path / "not-created.db"
    cmd = (
        [sys.executable, "-c", "import sys; sys.stdin.read()"]
        if silent
        else [str(tmp_path / "absent")]
    )
    local = Mock(return_value=[])
    start = time.monotonic()
    with McpShop(db, local, events.append, timeout=0.3, command=cmd) as shop:
        assert (
            shop.dispatch(session, StockCall(call_id="x", args={"sku": "KB75"})).error
            == "UNAVAILABLE"
        )
        assert shop.dispatch(session, refund).error == "UNAVAILABLE"
        assert shop.propose(session, refund, []).error == "UNAVAILABLE"
        assert time.monotonic() - start < 3
        search = SearchCall(call_id="local", args={"query": "Đổi trả", "sku": None})
        assert shop.dispatch(session, search).ok
        local.assert_called_once_with("Đổi trả", None)
        with pytest.raises(ConnectionError):
            shop.snapshot()
    assert not db.exists() and not shop._connection.thread.is_alive()
    assert len([e for e in events if e.event == "tool"]) == 3


def test_X01_stock_exchange_and_audit(tmp_path, session, events, exchange, decide):
    with McpShop(tmp_path / "shop.db", lambda q, s: [], events.append) as shop:
        call = StockCall(call_id="s", args={"sku": "KB75"})
        stock = shop.dispatch(session, call)
        plan = shop.propose(session, exchange, [stock])
        approval = decide(plan)
        with pytest.raises(ValueError):
            shop.record_decision(session, decide(plan, "staff"))
        shop.record_decision(session, approval)
        assert shop.dispatch(session, exchange, plan, approval).ok
        assert shop.dispatch(session, call).data.available == 1
        assert len([e for e in events if e.event == "tool"]) == 3
