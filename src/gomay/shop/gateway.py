import json
from collections.abc import Callable
from pathlib import Path

from gomay.contracts.agent import Session
from gomay.contracts.knowledge import Passage
from gomay.contracts.quality import Event
from gomay.contracts.shop import (
    Approval,
    Order,
    OrderCall,
    OrderResult,
    Proposal,
    ReturnCall,
    SearchCall,
    SearchResult,
    Stock,
    StockCall,
    StockResult,
    TicketCall,
    ToolCall,
    ToolError,
    ToolResult,
)


class Gateway:
    """Read-only demo. No client or model input can enable writes."""

    def __init__(
        self,
        fixture: Path,
        search_policy: Callable[[str, str | None], list[Passage]],
        emit: Callable[[Event], None],
    ):
        self.fixture = fixture
        self.search_policy = search_policy
        self.emit = emit
        self.reset_fixture("demo", None)

    def reset_fixture(self, case_id: str, fault: str | None) -> None:
        # TODO(C1): load SQLite and reset one isolated database per trial.
        self.data = json.loads(self.fixture.read_text(encoding="utf-8"))
        self.fault = fault
        if fault == "empty":
            self.data["inventory"]["KB68"] = 0

    def snapshot(self) -> dict:
        return {**json.loads(json.dumps(self.data)), "tickets": [], "operations": []}

    def dispatch(
        self,
        session: Session,
        call: ToolCall,
        proposal: Proposal | None = None,
        approval: Approval | None = None,
    ) -> ToolResult:
        # TODO(C2, C3): require persisted staff decision before any mutation.
        result = self._read(session, call)
        self.emit(
            Event(
                run_id=session.run_id,
                seq=1,
                at=session.as_of,
                channel="audit",
                event="tool",
                call_id=call.call_id,
                request_id=None,
                actor_id="gateway",
                details={
                    "name": call.name,
                    "ok": result.ok,
                    "error": None if result.ok else result.error,
                },
            )
        )
        return result

    def _read(self, session: Session, call: ToolCall) -> ToolResult:
        def fail(code: str, hint: str) -> ToolError:
            return ToolError(call_id=call.call_id, name=call.name, error=code, hint=hint)

        if isinstance(call, OrderCall):
            for row in self.data["orders"]:
                if (
                    row["order_id"] == call.args.order_id
                    and row["customer_id"] == session.customer_id
                ):
                    order = Order.model_validate(
                        {k: v for k, v in row.items() if k != "customer_id"}
                    )
                    return OrderResult(call_id=call.call_id, data=order)
            return fail("ORDER_UNAVAILABLE", "Vui lòng kiểm tra lại mã đơn.")
        if isinstance(call, StockCall):
            if self.fault == "timeout":
                return fail("TIMEOUT", "Chưa xác định được tồn kho.")
            available = self.data["inventory"].get(call.args.sku)
            if available is None:
                return fail("NOT_FOUND", "Vui lòng kiểm tra mã sản phẩm.")
            return StockResult(
                call_id=call.call_id, data=Stock(sku=call.args.sku, available=available)
            )
        if isinstance(call, SearchCall):
            return SearchResult(
                call_id=call.call_id, data=self.search_policy(call.args.query, call.args.sku)
            )
        if isinstance(call, (TicketCall, ReturnCall)):
            return fail("FORBIDDEN", "Bản demo khóa toàn bộ thao tác ghi.")
        return fail("UNAVAILABLE", "C3 · Chưa có kho giao dịch để đối soát.")
