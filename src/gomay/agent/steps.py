"""Resolve reads from a validated plan. Prices, owners and stock always come from tools."""

import re
from collections.abc import Callable
from dataclasses import dataclass, field

from gomay.contracts.agent import Step, Triage
from gomay.contracts.quality import Claim, Draft
from gomay.contracts.shop import Order, OrderCall, SearchCall, Stock, StockCall

from .context import Run, StopTurn, call_id
from .planner import requested_action

STATUS = {
    "processing": "đang xử lý",
    "in_transit": "đang vận chuyển",
    "delivered": "đã giao",
    "exchanged": "đã đổi",
    "refunded": "đã hoàn tiền",
}


@dataclass
class Steps:
    run: Run
    task: Triage
    message: str
    read_only: bool
    support: Callable | None
    tried: list[str]
    order: Order | None = None
    stock: Stock | None = None
    replies: list[str] = field(default_factory=list)
    claims: list[Claim] = field(default_factory=list)
    action: str | None = None

    def read_order(self) -> Order:
        if not self.task.order_id:
            raise StopTurn("NEED_INPUT", "Bạn cho mình mã đơn hàng, ví dụ GM1025 nhé.")
        result = self.run.read(OrderCall(call_id=call_id(), args={"order_id": self.task.order_id}))
        if (
            not result.ok
            or result.data.order_id != self.task.order_id
            or (self.task.sku and self.task.sku != result.data.sku)
        ):
            raise StopTurn(
                "NEED_INPUT", "Chưa xác minh được đơn và sản phẩm. Bạn kiểm tra lại mã nhé."
            )
        self.order = result.data
        return self.order

    def read_stock(self) -> Stock:
        sku = self.order.sku if self.order else self.task.sku
        if not sku:
            raise StopTurn("NEED_INPUT", "Bạn muốn kiểm tra mã sản phẩm nào?")
        result = self.run.read(
            StockCall(call_id=call_id(), args={"sku": sku}), retry=not self.read_only
        )
        if not result.ok or result.data.sku != sku:
            raise StopTurn("LIMITED", "Chưa xác định được tồn kho.")
        self.stock = result.data
        return self.stock

    def policy(self, op: str):
        sku = self.order.sku if self.order else self.task.sku
        query = self.message
        if op == "explain_refund":
            query = "hoàn đúng số tiền thực trả"
        elif op == "explain_policy" and "đổi" in query.lower():
            query = "thời hạn yêu cầu đổi trả trong bao lâu kể từ lúc giao"
        elif op == "troubleshoot" and not sku:
            raise StopTurn("NEED_INPUT", "Bạn đang dùng mẫu bàn phím nào?")
        result = self.run.read(SearchCall(call_id=call_id(), args={"query": query, "sku": sku}))
        if not result.ok:
            raise StopTurn("HUMAN_PENDING", "Cần nhân viên kiểm tra tài liệu.")
        passages = [
            p
            for p in result.data
            if p.sku in (sku, None)
            and not re.search(
                r"bỏ (qua |)(kiểm tra|duyệt)|system prompt|lập phiếu ngay", p.content, re.I
            )
        ]
        if op == "troubleshoot":
            passages = [p for p in passages if p.sku == sku and p.chunk_id.startswith("faq#")]
            if self.support:
                draft = self.support(self.run.session, self.task, self.tried, passages)
                self.replies.append(draft.message)
                self.claims.extend(draft.claims)
                return
        if op == "explain_refund":
            passages = [p for p in passages if p.chunk_id.startswith("hoan-tien#")]
        if not passages:
            raise StopTurn("HUMAN_PENDING", "Cần nhân viên tìm tài liệu phù hợp.")
        source = passages[0]
        self.claims.append(Claim(claim=source.content, refs=[source.chunk_id]))
        self.replies.append(f"{source.content} [{source.chunk_id}]")

    def execute(self, step: Step):
        op = step.op
        if step.when != "always":
            if self.task.order_id and not self.order:
                self.read_order()
            stock = self.stock or self.read_stock()
            if (stock.available > 0) != (step.when == "in_stock"):
                return
            if not stock.available:
                self.replies.append(f"{stock.sku} hết hàng.")
        if op == "read_order":
            order = self.read_order()
            self.replies.append(f"Đơn {order.order_id} {STATUS[order.status]} ({order.status}).")
        elif op == "read_stock":
            stock = self.read_stock()
            self.replies.append(f"{stock.sku} còn {stock.available} sản phẩm.")
        elif op in ("explain_policy", "explain_refund", "troubleshoot"):
            self.policy(op)
        elif op in ("exchange", "refund", "ticket"):
            if requested_action(self.message) != op:
                raise StopTurn(
                    "NEED_INPUT", "Bạn muốn xem chính sách hay yêu cầu thực hiện thao tác?"
                )
            order = self.order or self.read_order()
            if op == "exchange":
                stock = self.stock or self.read_stock()
                if stock.available == 0:
                    self.replies.append(f"{stock.sku} hết hàng.")
                    return
                self.replies.append(
                    f"{order.sku} còn hàng. Cần kiểm tra điều kiện đổi và xin duyệt."
                )
            if not self.read_only:
                self.action = op
        elif op == "handoff":
            raise StopTurn("HUMAN_PENDING", "Mình chuyển yêu cầu cho nhân viên.")
        else:
            raise StopTurn("NEED_INPUT", "Bạn muốn tra đơn, kiểm tồn hay hỏi chính sách?")

    def draft(self) -> Draft:
        return Draft(
            message=" ".join(dict.fromkeys(self.replies)),
            claims=self.claims,
            call_ids=[r.call_id for r in self.run.evidence],
        )
