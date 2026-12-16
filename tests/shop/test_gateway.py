from pathlib import Path

import pytest
from pydantic import TypeAdapter

from gomay.contracts.shop import Approval, OrderArgs, OrderCall, Proposal, ToolCall, ToolError
from gomay.shop.gateway import Gateway


@pytest.fixture
def gateway():
    events = []
    return Gateway(Path("data/shop/demo.json"), lambda query, sku: [], events.append), events


def test_owner_is_checked(session, gateway):
    shop, events = gateway
    call = OrderCall(call_id="t1", args=OrderArgs(order_id="GM1025"))
    result = shop.dispatch(session, call)
    assert isinstance(result, ToolError)
    assert result.error == "ORDER_UNAVAILABLE"
    assert "C02" not in result.model_dump_json()
    other = session.model_copy(update={"customer_id": "C02"})
    assert (
        shop.dispatch(other, call.model_copy(update={"call_id": "t2"})).data.status == "in_transit"
    )
    assert [e.details["ok"] for e in events] == [False, True]


@pytest.mark.parametrize("idx", [3, 4])
def test_no_demo_writes_even_with_client_supplied_approval(idx, session, gateway, examples):
    shop, events = gateway
    before = shop.snapshot()
    call = TypeAdapter(ToolCall).validate_python(examples["tool_examples"][idx]["call"])
    result = shop.dispatch(
        session,
        call,
        Proposal.model_validate(examples["Proposal"]),
        Approval.model_validate(examples["Approval"]),
    )
    assert not result.ok and result.error == "FORBIDDEN"
    assert events[-1].details["name"] == call.name
    assert shop.snapshot() == before
