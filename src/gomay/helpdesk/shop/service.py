"""Synchronous tool gateway. The trusted staff channel alone records approvals."""

import sqlite3
from collections.abc import Callable

from pydantic import ValidationError

from gomay.contracts.agent import Session
from gomay.contracts.knowledge import Passage
from gomay.contracts.quality import Event
from gomay.contracts.shop import (
    Approval,
    OperationCall,
    OperationResult,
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
    WriteCall,
    WriteResult,
)

from . import business
from .audit import event, tool_event
from .specs import CALL
from .store import ShopStore

SearchPolicy = Callable[[str, str | None], list[Passage]]
Emit = Callable[[Event], None]

_HINTS = {
    "INVALID_ARGUMENT": "Vui lòng kiểm tra lại thông tin yêu cầu.",
    "ORDER_UNAVAILABLE": "Chưa tra được đơn này. Vui lòng kiểm tra lại mã đơn.",
    "FORBIDDEN": "Yêu cầu chưa đủ điều kiện hoặc chưa được duyệt đúng quyền.",
    "NOT_FOUND": "Vui lòng kiểm tra mã sản phẩm.",
    "STALE_APPROVAL": "Thông tin đã thay đổi. Cần kiểm tra và lập đề xuất mới.",
    "TIMEOUT": "Đã hết thời gian chờ. Chưa xác định được tồn kho.",
    "WRITE_UNKNOWN": "Chưa xác minh được kết quả. Cần đối soát trước khi tiếp tục.",
    "UNAVAILABLE": "Tạm thời không kết nối được với cửa hàng.",
}


def failure(call: ToolCall, code: str) -> ToolError:
    return ToolError(call_id=call.call_id, name=call.name, error=code, hint=_HINTS[code])


def validated(call: ToolCall) -> ToolCall:
    # Recheck even constructed models: model_copy(update=...) skips Pydantic validation.
    return CALL.validate_python(call.model_dump(warnings=False), strict=True)


def search(
    session: Session, call: SearchCall, search_policy: SearchPolicy, emit: Emit
) -> ToolResult:
    try:
        result = SearchResult(
            call_id=call.call_id, data=search_policy(call.args.query, call.args.sku)
        )
    except Exception:
        result = failure(call, "UNAVAILABLE")
    emit(tool_event(session, call, result))
    return result


class ShopService:
    def __init__(self, store: ShopStore, search_policy: SearchPolicy, emit: Emit):
        self.store = store
        self.search_policy = search_policy
        self.emit = emit

    def reset_fixture(self, case_id: str, fault: str | None) -> None:
        self.store.reset_fixture(case_id, fault)

    def snapshot(self) -> dict:
        return self.store.snapshot()

    def dispatch(
        self,
        session: Session,
        call: ToolCall,
        proposal: Proposal | None = None,
        approval: Approval | None = None,
    ) -> ToolResult:
        filtered = False
        created = False
        try:
            call = validated(call)
            if isinstance(call, SearchCall):
                return search(session, call, self.search_policy, self.emit)
            writing = isinstance(call, (TicketCall, ReturnCall))
            with self.store.transaction(write=writing) as db:
                fault = db.execute("SELECT fault FROM settings").fetchone()[0]
                if isinstance(call, OrderCall):
                    order, filtered = business.owned_order(db, session, call.args.order_id)
                    result = OrderResult(call_id=call.call_id, data=order)
                elif isinstance(call, StockCall):
                    if fault == "timeout":
                        raise business.Refused("TIMEOUT")
                    count = business.stock(db, call.args.sku)
                    result = StockResult(
                        call_id=call.call_id, data=Stock(sku=call.args.sku, available=count)
                    )
                elif isinstance(call, OperationCall):
                    if fault == "unknown_operation":
                        raise business.Refused("UNAVAILABLE")
                    receipt = business.operation(db, session, call.args.request_id)
                    result = OperationResult(
                        call_id=call.call_id, data=[receipt] if receipt else []
                    )
                else:
                    receipt, created = business.write(db, session, call, proposal, approval)
                    result = WriteResult(call_id=call.call_id, name=call.name, data=receipt)
            # Inject lost replies only after SQLite successfully committed.
            if created and fault in ("timeout_after_commit", "unknown_operation"):
                result = failure(call, "WRITE_UNKNOWN")
        except business.Refused as exc:
            result = failure(call, exc.code)
        except ValidationError:
            result = failure(call, "INVALID_ARGUMENT")
        except sqlite3.Error:
            result = failure(call, "UNAVAILABLE")
        if filtered:
            self.emit(
                event(
                    session,
                    "injection_filtered",
                    {"source": call.name, "note_redacted": True},
                    call_id=call.call_id,
                )
            )
        self.emit(tool_event(session, call, result, proposal, approval))
        return result

    def propose(
        self, session: Session, call: WriteCall, evidence: list[ToolResult]
    ) -> Proposal | ToolError:
        try:
            call = validated(call)
            if not isinstance(call, (TicketCall, ReturnCall)):
                raise business.Refused("INVALID_ARGUMENT")
            with self.store.transaction(write=True) as db:
                result = business.propose(db, session, call, evidence)
        except business.Refused as exc:
            result = failure(call, exc.code)
        except ValidationError:
            result = failure(call, "INVALID_ARGUMENT")
        except sqlite3.Error:
            result = failure(call, "UNAVAILABLE")
        self.emit(
            event(
                session,
                "proposal",
                {
                    "name": call.name,
                    "error": result.error if isinstance(result, ToolError) else None,
                },
                call_id=call.call_id,
                request_id=result.request_id if isinstance(result, Proposal) else None,
            )
        )
        return result

    def proposal(self, request_id: str) -> Proposal | None:
        with self.store.transaction() as db:
            return business.proposal(db, request_id)

    def decision(self, request_id: str) -> Approval | None:
        with self.store.transaction() as db:
            return business.decision(db, request_id)

    def pending(self) -> list[Proposal]:
        with self.store.transaction() as db:
            return [
                Proposal.model_validate_json(row[0])
                for row in db.execute(
                    """SELECT body FROM proposals WHERE cancelled=0
                   AND request_id NOT IN (SELECT request_id FROM decisions) ORDER BY rowid"""
                )
            ]

    def record_decision(self, session: Session, approval: Approval) -> None:
        try:
            approval = Approval.model_validate(approval.model_dump(warnings=False), strict=True)
            with self.store.transaction(write=True) as db:
                business.record_decision(db, session, approval)
        except ValueError:
            self.emit(
                event(
                    session,
                    "blocked",
                    {"reason": "invalid_approval"},
                    request_id=approval.request_id,
                )
            )
            raise
        self.emit(
            event(
                session,
                "approval",
                {"role": approval.role, "decision": approval.decision},
                actor=approval.actor_id,
                request_id=approval.request_id,
            ).model_copy(update={"at": approval.at})
        )

    def cancel(self, request_id: str) -> None:
        with self.store.transaction(write=True) as db:
            plan = business.proposal(db, request_id)
            if plan is None:
                return
            committed = business.operation(db, plan.session, request_id)
            if not committed:
                db.execute("UPDATE proposals SET cancelled=1 WHERE request_id=?", (request_id,))
        if committed:
            self.emit(
                event(
                    plan.session,
                    "blocked",
                    {"reason": "already_committed", "target": "cancel"},
                    request_id=request_id,
                )
            )
            raise business.Refused("STALE_APPROVAL")
        self.emit(event(plan.session, "cancel", {"name": plan.write.name}, request_id=request_id))
