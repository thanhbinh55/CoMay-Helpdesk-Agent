from typing import Annotated, Literal

from pydantic import AwareDatetime, Field

from .base import Contract, OrderId, Sku, Text


class Session(Contract):
    run_id: Text
    thread_id: Text
    customer_id: Text
    as_of: AwareDatetime


class Step(Contract):
    when: Literal["always", "in_stock", "out_of_stock"]
    op: Literal[
        "read_order",
        "read_stock",
        "explain_policy",
        "explain_refund",
        "ticket",
        "exchange",
        "refund",
        "troubleshoot",
        "clarify",
        "handoff",
    ]


class Triage(Contract):
    intent: Literal[
        "order_status", "stock", "policy", "ticket", "return_request", "support", "other"
    ]
    order_id: OrderId | None
    phone: Annotated[str, Field(pattern=r"^0[0-9]{9}$")] | None
    sku: Sku | None
    steps: list[Step] = Field(min_length=1, max_length=5)


class Turn(Contract):
    status: Literal[
        "DONE", "NEED_INPUT", "WAIT_APPROVAL", "DENIED", "LIMITED", "HUMAN_PENDING", "HUMAN_ACTIVE"
    ]
    message: Text
    request_id: Text | None = None
