import pytest

from gomay.contracts.shop import Approval, ReturnCall, TicketCall
from gomay.helpdesk.shop import ShopService, ShopStore


@pytest.fixture
def events():
    return []


@pytest.fixture
def shop(tmp_path, events):
    return ShopService(ShopStore(tmp_path / "shop.db"), lambda q, sku: [], events.append)


@pytest.fixture
def refund():
    return ReturnCall(
        call_id="w1",
        args={"action": "refund", "order_id": "GM1024", "amount_vnd": 890000, "sku": None},
    )


@pytest.fixture
def exchange():
    return ReturnCall(
        call_id="w2",
        args={"action": "exchange", "order_id": "GM1026", "amount_vnd": None, "sku": "KB75"},
    )


@pytest.fixture
def ticket():
    return TicketCall(call_id="w3", args={"order_id": "GM1025", "subject": "Cáp lỗi"})


@pytest.fixture
def decide():
    def staff(plan, role="manager", choice="approve"):
        return Approval(
            request_id=plan.request_id,
            thread_id=plan.session.thread_id,
            actor_id="M01" if role == "manager" else "S01",
            role=role,
            decision=choice,
            at=plan.session.as_of,
        )

    return staff
