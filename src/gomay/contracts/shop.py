from typing import Annotated, Literal

from pydantic import AwareDatetime, Field, StrictBool, StrictInt

from .agent import Session
from .base import ChunkId, Contract, OrderId, Sku, Text
from .knowledge import Passage

Amount = Annotated[StrictInt, Field(gt=0)]
ToolName = Literal[
    "get_order_status",
    "check_stock",
    "search_policy",
    "create_ticket",
    "apply_return",
    "get_operation",
]


class Order(Contract):
    order_id: OrderId
    sku: Sku
    status: Literal["processing", "in_transit", "delivered", "exchanged", "refunded"]
    delivered_at: AwareDatetime | None
    paid_vnd: StrictInt = Field(ge=0)
    defect_confirmed: StrictBool
    version: Amount


class Receipt(Contract):
    request_id: Text
    record_id: Text
    order_id: OrderId | None
    action: Literal["ticket", "exchange", "refund"]
    amount_vnd: Amount | None
    sku: Sku | None


class OrderArgs(Contract):
    order_id: OrderId


class StockArgs(Contract):
    sku: Sku


class Stock(StockArgs):
    available: StrictInt = Field(ge=0)


class SearchArgs(Contract):
    query: Text
    sku: Sku | None


class TicketArgs(Contract):
    subject: Text = Field(max_length=120)
    order_id: OrderId | None


class RefundArgs(OrderArgs):
    action: Literal["refund"]
    amount_vnd: Amount
    sku: None


class ExchangeArgs(OrderArgs):
    action: Literal["exchange"]
    amount_vnd: None
    sku: Sku


class OperationArgs(Contract):
    request_id: Text


class Call(Contract):
    call_id: Text


class OrderCall(Call):
    name: Literal["get_order_status"] = "get_order_status"
    args: OrderArgs


class StockCall(Call):
    name: Literal["check_stock"] = "check_stock"
    args: StockArgs


class SearchCall(Call):
    name: Literal["search_policy"] = "search_policy"
    args: SearchArgs


class TicketCall(Call):
    name: Literal["create_ticket"] = "create_ticket"
    args: TicketArgs


class ReturnCall(Call):
    name: Literal["apply_return"] = "apply_return"
    args: RefundArgs | ExchangeArgs = Field(discriminator="action")


class OperationCall(Call):
    name: Literal["get_operation"] = "get_operation"
    args: OperationArgs


WriteCall = Annotated[TicketCall | ReturnCall, Field(discriminator="name")]
ToolCall = Annotated[
    OrderCall | StockCall | SearchCall | TicketCall | ReturnCall | OperationCall,
    Field(discriminator="name"),
]


class Success(Call):
    ok: Literal[True] = True


class OrderResult(Success):
    name: Literal["get_order_status"] = "get_order_status"
    data: Order


class StockResult(Success):
    name: Literal["check_stock"] = "check_stock"
    data: Stock


class SearchResult(Success):
    name: Literal["search_policy"] = "search_policy"
    data: list[Passage] = Field(max_length=3)


class WriteResult(Success):
    name: Literal["create_ticket", "apply_return"]
    data: Receipt


class OperationResult(Success):
    name: Literal["get_operation"] = "get_operation"
    data: list[Receipt]


class ToolError(Call):
    name: ToolName
    ok: Literal[False] = False
    error: Literal[
        "INVALID_ARGUMENT",
        "ORDER_UNAVAILABLE",
        "FORBIDDEN",
        "NOT_FOUND",
        "STALE_APPROVAL",
        "TIMEOUT",
        "WRITE_UNKNOWN",
        "UNAVAILABLE",
    ]
    hint: Text


ToolResult = (
    Annotated[
        OrderResult | StockResult | SearchResult | WriteResult | OperationResult,
        Field(discriminator="name"),
    ]
    | ToolError
)


class Proposal(Contract):
    request_id: Text
    session: Session
    write: WriteCall
    order_version: Amount | None
    policy_refs: list[ChunkId]
    policy_version: Text


class Approval(Contract):
    request_id: Text
    thread_id: Text
    actor_id: Text
    role: Literal["staff", "manager"]
    decision: Literal["approve", "reject", "revise"]
    at: AwareDatetime
