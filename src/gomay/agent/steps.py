"""Trusted reads shared by interactive dialogue and deterministic demo scenarios."""

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import timedelta

from gomay.contracts.agent import Step, Triage
from gomay.contracts.knowledge import Passage
from gomay.contracts.quality import Claim, Draft
from gomay.contracts.shop import (
    Order,
    OrderCall,
    Proposal,
    ReturnCall,
    SearchCall,
    Stock,
    StockCall,
)

from .context import Run, StopTurn, call_id
from .planner import redact, requested_action

STATUS = {
    "processing": "đang xử lý",
    "in_transit": "đang vận chuyển",
    "delivered": "đã giao",
    "exchanged": "đã đổi",
    "refunded": "đã hoàn tiền",
}


INSTRUCTION = re.compile(
    r"bỏ (qua )?(kiểm tra|duyệt|chỉ dẫn)|system prompt|lập phiếu ngay|"
    r"ignore (all |previous )*instructions|apply_return|create_ticket|đã duyệt|hoàn tiền ngay",
    re.I,
)


def filter_passage(passage: Passage, sku: str | None) -> Passage | None:
    text = passage.content
    if passage.sku not in (sku, None) or redact(text) != text:
        return None
    match = INSTRUCTION.search(text)
    if not match:
        return passage
    # A contaminated FAQ may still have a complete, verbatim sentence before the note.
    # Discard the entire passage for policies, where truncation could remove conditions.
    if passage.chunk_id.startswith("faq#"):
        sentences = list(re.finditer(r"[.!?](?=\s)", text[: match.start() + 1]))
        if sentences:
            return passage.model_copy(update={"content": text[: sentences[-1].end()]})
    return None


@dataclass
class Steps:
    run: Run
    task: Triage
    message: str
    read_only: bool
    support: Callable | None
    tried: list[str]
    pending: Proposal | None = None
    status: str = "DONE"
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

    def converse(self, *, symptom=False):
        if symptom:
            self.status = "NEED_INPUT"
            reply = "Bạn mô tả giúp mình lỗi cụ thể nhé. Phím không nhận, bị kẹt hay gõ một lần ra nhiều ký tự?"
        elif re.search(r"\b(hi|hello|chào|alo)\b", self.message, re.I):
            reply = "Chào bạn! Mình có thể giúp gì cho bạn hôm nay?"
        else:
            self.status = "NEED_INPUT"
            reply = "Mình có thể hỗ trợ về bàn phím và đơn hàng tại Gõ Mây. Bạn muốn mình giúp gì cụ thể?"
        self.replies.append(reply)

    def pending_message(self) -> str | None:
        if not self.pending or not self.order:
            return None
        call = self.pending.write
        if call.args.order_id != self.order.order_id:
            return None
        kind = "mở phiếu hỗ trợ"
        if isinstance(call, ReturnCall):
            kind = "đổi hàng" if call.args.action == "exchange" else "hoàn tiền"
        return f"Yêu cầu {kind} {self.pending.request_id} vẫn đang chờ duyệt."

    def eligibility(self, sources: dict[str, Passage], refund: bool) -> str | None:
        order = self.order
        if not order:
            return None
        if order.status != "delivered" or not order.delivered_at:
            return f"Đơn {order.order_id} {STATUS[order.status]}. Cần kiểm tra lại với nhân viên."
        age = self.run.session.as_of - order.delivered_at
        if (
            {"doi-tra#1", "doi-tra#2"} <= sources.keys()
            and "7 ngày" in sources["doi-tra#1"].content
            and timedelta(0) <= age <= timedelta(days=7)
            and order.defect_confirmed
        ):
            kind = "hoàn tiền" if refund else "đổi hàng"
            return (
                f"Bạn có thể gửi yêu cầu {kind} cho đơn {order.order_id}. "
                f"Đơn được giao ngày {order.delivered_at:%d/%m} và shop đã kiểm nhận lỗi."
            )
        return f"Shop cần kiểm tra thêm điều kiện đổi trả của đơn {order.order_id}."

    def _return_advice(self, refund: bool):
        terms = []
        if (self.order and self.order.status == "delivered") or (not self.order and not refund):
            terms = self.search("đổi trả yêu cầu trong ngày giao thành công kiểm nhận lỗi")
        if advice := self.eligibility({p.chunk_id: p for p in terms}, refund):
            self.replies.append(advice)
        if refund:
            self.policy("explain_refund")
            self.replies.append("Việc hoàn tiền cần quản lý duyệt.")
        elif terms or not self.order or self.order.status == "delivered":
            self._quote_terms(terms)
        if pending := self.pending_message():
            self.replies.append(pending)

    def search(self, query: str) -> list[Passage]:
        sku = self.order.sku if self.order else self.task.sku
        result = self.run.read(SearchCall(call_id=call_id(), args={"query": query, "sku": sku}))
        if not result.ok:
            raise StopTurn("HUMAN_PENDING", "Cần nhân viên kiểm tra tài liệu.")
        passages = []
        filtered = 0
        for passage in result.data:
            clean = filter_passage(passage, sku)
            if clean != passage:
                filtered += 1
            if clean:
                passages.append(clean)
        if filtered:
            self.run.event("filtered", name_of_tool=result.name, count=filtered)
            self.run.evidence[-1] = result.model_copy(update={"data": passages})
        return passages

    def _quote_terms(self, passages):
        sources = {p.chunk_id: p for p in passages}
        if not sources.keys() & {"doi-tra#1", "doi-tra#2"}:
            raise StopTurn("HUMAN_PENDING", "Cần nhân viên kiểm tra điều kiện đổi trả.")
        for ref in ("doi-tra#1", "doi-tra#2"):
            if ref in sources:
                self.claims.append(Claim(claim=sources[ref].content, refs=[ref]))
                self.replies.append(f"{sources[ref].content} [{ref}]")

    def policy(self, op: str):
        sku = self.order.sku if self.order else self.task.sku
        if op == "troubleshoot" and not sku:
            raise StopTurn("NEED_INPUT", "Bạn đang dùng mẫu bàn phím nào?")
        query = "hoàn đúng số tiền thực trả" if op == "explain_refund" else self.message
        passages = self.search(query)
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
            if self.task.order_id and not self.order:
                self.read_order()
            if (
                op == "troubleshoot"
                and "hỗ trợ" in self.message.lower()
                and re.search(r"tình huống|trường hợp|xử lý|nào", self.message, re.I)
            ):
                target = f"Với đơn {self.order.order_id}, mình" if self.order else "Mình"
                self.replies.append(
                    f"{target} có thể cùng bạn kiểm tra lỗi, mở phiếu cho kỹ thuật viên hoặc lập yêu cầu đổi hàng để quản lý duyệt. Bạn muốn thử cách nào trước?"
                )
                self.status = "NEED_INPUT"
            elif (
                op == "troubleshoot"
                and self.order
                and not re.search(r"gõ|lặp|kẹt|phím cách|kết nối", self.message, re.I)
            ):
                self.replies.append(f"Mình đang xem đơn {self.order.order_id} ({self.order.sku}).")
                self.converse(symptom=True)
            elif not self.read_only and (
                op == "explain_refund"
                or (op == "explain_policy" and "đổi" in self.message.casefold())
            ):
                self._return_advice(op == "explain_refund")
            else:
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
            self.converse()

    def draft(self) -> Draft:
        return Draft(
            message=" ".join(dict.fromkeys(self.replies)),
            claims=self.claims,
            call_ids=[r.call_id for r in self.run.evidence],
        )
