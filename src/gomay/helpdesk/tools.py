"""The six contract tools and the support step, as harness tools.

The model fills arguments only. Customer, call id, request id and approval come from the host. A write is
proposed before approval and executed after it: `plan` freezes the request in the shop, `run` writes it,
reads it back and reconciles a lost reply (module 08).
"""

import datetime as dt
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from gomay.contracts.agent import Step, Triage
from gomay.contracts.base import OrderId, Sku
from gomay.contracts.shop import (
    ExchangeArgs,
    OperationArgs,
    OperationCall,
    OperationResult,
    Order,
    OrderArgs,
    OrderCall,
    Receipt,
    RefundArgs,
    ReturnCall,
    SearchArgs,
    SearchCall,
    SearchResult,
    StockArgs,
    StockCall,
    TicketArgs,
    TicketCall,
    ToolResult,
    WriteResult,
)
from gomay.contracts.shop import ToolError as Refusal
from gomay.harness.permission import SideEffect
from gomay.harness.tools import Plan, Tool, ToolContext, ToolError
from gomay.knowledge.rules import RETURN_RULES
from gomay.knowledge.support import SupportGuide, note, note_with_model
from gomay.knowledge.text import find_skus

from .host import Host
from .shop.specs import TOOL_SPECS


class ReturnArgs(BaseModel):
    """One flat shape for the model. The contract's refund and exchange types are built from it."""

    model_config = ConfigDict(extra="forbid", strict=True)
    order_id: OrderId
    action: str = Field(
        pattern="^(refund|exchange)$", description="refund là hoàn tiền, exchange là đổi"
    )
    amount_vnd: int | None = Field(
        None, description="Số tiền khách đã trả theo đơn, chỉ khi refund"
    )
    sku: Sku | None = Field(None, description="Đúng mã hàng trong đơn, chỉ khi exchange")


class SupportArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    report: str = Field(
        min_length=1, max_length=600, description="Lời khách mô tả lỗi, chép nguyên văn"
    )
    sku: Sku | None = Field(None, description="Mẫu bàn phím nếu đã biết")


def _unwrap(result: ToolResult) -> Any:
    if isinstance(result, Refusal):
        raise ToolError(result.error, result.hint)
    return result.data


def _order(args: OrderArgs, context: ToolContext) -> dict:
    call = OrderCall(call_id=context.call_id, args=args)
    order = _unwrap(context.host.call(call))
    # Date arithmetic and eligibility are code's job. The model only reports the outcome.
    return {
        "order": order.model_dump(mode="json"),
        "return_check": return_check(order, context.host.session.as_of),
    }


def return_check(order: Order, at: dt.datetime) -> dict:
    open_until = order.delivered_at + RETURN_RULES.window if order.delivered_at else None
    in_window = RETURN_RULES.within_window(order.delivered_at, at)
    return {
        "within_window": in_window,
        "window_ends": open_until.isoformat() if open_until else None,
        "days_left": max(0, (open_until - at).days) if open_until else None,
        "defect_confirmed": order.defect_confirmed,
        "eligible": order.status == "delivered" and in_window and order.defect_confirmed,
    }


def _stock(args: StockArgs, context: ToolContext) -> dict:
    return _unwrap(context.host.call(StockCall(call_id=context.call_id, args=args))).model_dump()


def _search(args: SearchArgs, context: ToolContext) -> dict:
    found = _unwrap(context.host.call(SearchCall(call_id=context.call_id, args=args)))
    if not found:
        return {"passages": [], "hint": "Không có đoạn phù hợp. Tìm lại một lần bằng từ ngữ khác."}
    return {"passages": [p.model_dump() for p in found]}


def _operation(args: OperationArgs, context: ToolContext) -> dict:
    found = _unwrap(context.host.call(OperationCall(call_id=context.call_id, args=args)))
    return {"receipts": [r.model_dump(mode="json") for r in found]}


def _ticket_call(args: TicketArgs, call_id: str) -> TicketCall:
    return TicketCall(call_id=call_id, args=args)


def _return_call(args: ReturnArgs, call_id: str) -> ReturnCall:
    if args.action == "refund":
        if args.amount_vnd is None or args.sku is not None:
            raise ToolError("INVALID_ARGUMENT", "Hoàn đúng amount_vnd đã trả, không gửi sku.")
        values = RefundArgs(
            order_id=args.order_id, action="refund", amount_vnd=args.amount_vnd, sku=None
        )
    else:
        if args.sku is None or args.amount_vnd is not None:
            raise ToolError("INVALID_ARGUMENT", "Đổi đúng sku trong đơn, không gửi amount_vnd.")
        values = ExchangeArgs(
            order_id=args.order_id, action="exchange", amount_vnd=None, sku=args.sku
        )
    return ReturnCall(call_id=call_id, args=values)


def _summary(call: TicketCall | ReturnCall) -> str:
    if isinstance(call, TicketCall):
        order = f" cho đơn {call.args.order_id}" if call.args.order_id else ""
        return f"Mở phiếu hỗ trợ{order}: {call.args.subject}"
    if call.args.action == "refund":
        return f"Hoàn {call.args.amount_vnd:,} đ cho đơn {call.args.order_id}".replace(",", ".")
    return f"Đổi {call.args.sku} cùng mã cho đơn {call.args.order_id}"


def _write_tool(name: str, args_model: type[BaseModel], build) -> Tool:
    spec = TOOL_SPECS[name]

    def plan(args, context: ToolContext) -> Plan:
        host: Host = context.host
        call = build(args, context.call_id)
        proposal = host.shop.propose(host.session, call, host.evidence)
        if isinstance(proposal, Refusal):
            raise ToolError(proposal.error, proposal.hint)
        details = {"policy_refs": proposal.policy_refs, "order_version": proposal.order_version}
        return Plan(proposal.request_id, _summary(call), details)

    def run(args, context: ToolContext) -> dict:
        receipt = write_once(context.host, context.request_id, context.call_id)
        context.host.receipts.append(receipt)
        return {"receipt": receipt.model_dump(mode="json"), "verified": True}

    return Tool(
        name=name,
        description=spec.description,
        args_model=args_model,
        run=run,
        plan=plan,
        side_effect=SideEffect(spec.level),
        max_calls_per_turn=2,
        timeout_s=20,
    )


def write_once(host: Host, request_id: str, call_id: str) -> Receipt:
    """Execute an approved proposal and prove that it happened exactly once.

    A lost reply is settled by reading the request back. Only a definite "not written" allows one more try
    with the same request id. Anything unclear freezes writing and goes to a person (X08).
    """
    proposal, approval = host.shop.proposal(request_id), host.shop.decision(request_id)
    if proposal is None or approval is None:
        raise ToolError("STALE_APPROVAL", "Yêu cầu không còn hiệu lực. Cần lập đề xuất mới.")
    # A crash can fall anywhere between the durable decision and the result log.
    # On recovery, read first and allow one submission only after a definite absence.
    for attempt in (0, 1) if host.recovering else (1, 2):
        result = None
        if attempt:
            call = proposal.write.model_copy(update={"call_id": f"{call_id}#{attempt}"})
            result = host.call(call, proposal, approval)
            if isinstance(result, Refusal) and result.error not in ("WRITE_UNKNOWN", "TIMEOUT"):
                raise ToolError(result.error, result.hint)
        check = host.call(
            OperationCall(
                call_id=f"{call_id}#{attempt}r", args=OperationArgs(request_id=request_id)
            )
        )
        if not isinstance(check, OperationResult) or len(check.data) > 1:
            break
        if check.data:
            receipt = check.data[0]
            if _matches(receipt, proposal) and (
                not isinstance(result, WriteResult) or result.data == receipt
            ):
                return receipt
            break
        if isinstance(result, WriteResult):
            break  # The shop said yes, yet nothing is on record.
    host.write_unknown = request_id
    raise ToolError(
        "WRITE_UNKNOWN", "Chưa xác minh được giao dịch. Không gửi lại. Nhân viên sẽ đối soát."
    )


def _matches(receipt: Receipt, proposal) -> bool:
    call = proposal.write
    if receipt.request_id != proposal.request_id or receipt.order_id != call.args.order_id:
        return False
    if isinstance(call, TicketCall):
        return receipt.action == "ticket" and receipt.sku is None and receipt.amount_vnd is None
    wanted = (call.args.action, call.args.amount_vnd, call.args.sku)
    return (receipt.action, receipt.amount_vnd, receipt.sku) == wanted


def _support_tool(guide: SupportGuide, model_call) -> Tool:
    def run(args: SupportArgs, context: ToolContext) -> dict:
        host: Host = context.host
        # The model can request a step, but cannot supply a new symptom, SKU or outcome.
        message = host.support_message
        if host.support is None:
            skus = find_skus(message)
            sku = skus[0] if len(skus) == 1 else host.triage.sku if host.triage else None
            triage = Triage(
                intent="support",
                order_id=None,
                phone=None,
                sku=sku,
                steps=[Step(when="always", op="troubleshoot")],
            )
            if not host.noted:
                host.tried = (
                    note_with_model(message, host.tried, model_call)
                    if model_call
                    else note(message, host.tried)
                )
            query = guide.query(triage, host.tried, message)
            call = SearchCall(call_id=context.call_id, args=SearchArgs(query=query, sku=triage.sku))
            result = host.call(call)
            passages = result.data if isinstance(result, SearchResult) else []
            host.support = guide.decide(host.session, triage, host.tried, passages)
            host.tried = host.support.tried
        decision = host.support
        payload = {"kind": decision.kind, "say": decision.draft.message}
        if decision.handoff:
            payload["handoff"] = decision.handoff.summary
        return payload

    return Tool(
        name="support_step",
        description="Chọn câu hỏi hoặc bước sửa lỗi bàn phím tiếp theo từ tài liệu đúng mẫu, bỏ bước khách đã thử. "
        "Dùng khi khách báo phím gõ đúp, phím không nhận, máy không nhận bàn phím, hoặc báo kết quả của bước "
        "vừa làm. Gửi lại khách đúng nội dung `say`, giữ nguyên mã nguồn.",
        args_model=SupportArgs,
        run=run,
        exclusive=True,
        max_calls_per_turn=2,
    )


def build_tools(guide: SupportGuide, model_call=None) -> list[Tool]:
    def read(name: str, args_model, run) -> Tool:
        spec = TOOL_SPECS[name]
        return Tool(name, spec.description, args_model, run, SideEffect(spec.level))

    return [
        read("get_order_status", OrderArgs, _order),
        read("check_stock", StockArgs, _stock),
        read("search_policy", SearchArgs, _search),
        read("get_operation", OperationArgs, _operation),
        _support_tool(guide, model_call),
        _write_tool("create_ticket", TicketArgs, _ticket_call),
        _write_tool("apply_return", ReturnArgs, _return_call),
    ]
