"""LangGraph checkpoint for a single immutable, staff-approved request."""

import sqlite3
from collections.abc import Callable
from typing import TypedDict

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from gomay.contracts.agent import Session, Turn
from gomay.contracts.quality import Draft
from gomay.contracts.shop import (
    Approval,
    OperationCall,
    OperationResult,
    Proposal,
    Receipt,
    ReturnCall,
    SearchCall,
    SearchResult,
    TicketCall,
    WriteResult,
)

from .context import MAX_TOOLS, Run, StopTurn, call_id
from .steps import Steps


class State(TypedDict, total=False):
    proposal: dict
    tool_calls: int
    model_calls: int
    approval: dict
    turn: dict


def describe(proposal: Proposal) -> str:
    call = proposal.write
    args = call.args
    if isinstance(call, TicketCall):
        return f"Tạo phiếu cho {args.order_id} · {args.subject}"
    if args.action == "refund":
        return f"Hoàn {args.amount_vnd:,} đ cho đơn {args.order_id}".replace(",", ".")
    return f"Đổi {args.sku} cho đơn {args.order_id}"


def _matches(receipt: Receipt, proposal: Proposal) -> bool:
    call = proposal.write
    if receipt.request_id != proposal.request_id or receipt.order_id != call.args.order_id:
        return False
    if isinstance(call, TicketCall):
        return receipt.action == "ticket" and receipt.sku is None and receipt.amount_vnd is None
    return (
        receipt.action == call.args.action
        and receipt.amount_vnd == call.args.amount_vnd
        and receipt.sku == call.args.sku
    )


def _settle(run: Run, proposal: Proposal, approval: Approval, recovering: bool) -> Receipt | None:
    """An uncertain write is retried only after an authoritative empty read."""

    def lookup():
        result = run.read(
            OperationCall(call_id=call_id(), args={"request_id": proposal.request_id})
        )
        if not isinstance(result, OperationResult):
            return None
        return result.data

    if recovering:
        records = lookup()
        if records is None or len(records) > 1:
            return None
        if records:
            return records[0] if _matches(records[0], proposal) else None

    for attempt in range(1 if recovering else 2):
        if run.tool_calls + 2 > MAX_TOOLS:
            return None
        call = proposal.write.model_copy(update={"call_id": call_id()})
        result = run.call(call, proposal=proposal, approval=approval)
        if not result.ok and result.error not in {"TIMEOUT", "WRITE_UNKNOWN"}:
            raise StopTurn("DENIED", "Giao dịch bị từ chối. Vui lòng kiểm tra lại yêu cầu.")
        records = lookup()
        if records == [] and not result.ok and not recovering and attempt == 0:
            continue
        if not records or len(records) != 1 or not _matches(records[0], proposal):
            return None
        if isinstance(result, WriteResult) and records[0] != result.data:
            return None
        return records[0]
    return None


class Approvals:
    def __init__(
        self, db: sqlite3.Connection, *, shop, make_run: Callable, verify: Callable, events: list
    ):
        self.shop = shop
        self.make_run = make_run
        self.verify = verify
        self.events = events
        self.db = db
        db.execute("""CREATE TABLE IF NOT EXISTS active_requests (
            request_id TEXT PRIMARY KEY, customer TEXT, thread TEXT, uncertain INTEGER DEFAULT 0,
            UNIQUE(customer, thread))""")
        graph = StateGraph(State)
        graph.add_node("wait", self._wait)
        graph.add_node("execute", self._execute)
        graph.add_edge(START, "wait")
        graph.add_edge("wait", "execute")
        graph.add_edge("execute", END)
        self.graph = graph.compile(checkpointer=SqliteSaver(db))

    @staticmethod
    def _config(request_id: str):
        return {"configurable": {"thread_id": request_id}}

    @staticmethod
    def _wait(state: State):
        return {"approval": interrupt(state["proposal"])}

    def pending(self):
        return [row[0] for row in self.db.execute("SELECT request_id FROM active_requests")]

    def waiting_for(self, session: Session) -> Proposal | None:
        row = self.db.execute(
            "SELECT request_id FROM active_requests WHERE customer=? AND thread=? AND uncertain=0",
            (session.customer_id, session.thread_id),
        ).fetchone()
        if not row:
            return None
        snapshot = self.graph.get_state(self._config(row[0]))
        if snapshot.interrupts:
            return Proposal.model_validate(snapshot.values["proposal"])
        return None

    def proposal(self, request_id: str) -> Proposal | None:
        state = self.graph.get_state(self._config(request_id))
        if "proposal" in state.values:
            return Proposal.model_validate(state.values["proposal"])
        return None

    def cancel(self, run: Run):
        row = self.db.execute(
            "SELECT request_id FROM active_requests WHERE customer=? AND thread=? AND uncertain=0",
            (run.session.customer_id, run.session.thread_id),
        ).fetchone()
        if not row:
            return False
        request_id = row[0]
        snapshot = self.graph.get_state(self._config(request_id))
        if "approval" in snapshot.values:
            raise StopTurn("HUMAN_PENDING", "Nhân viên đang đối soát yêu cầu.")
        self.shop.cancel(request_id)
        self._close(request_id)
        run.event("cancel", audit=True, request_id=request_id)
        return True

    def _close(self, request_id):
        with self.db:
            self.db.execute("DELETE FROM active_requests WHERE request_id=?", (request_id,))

    def _unsettled(self, customer: str, except_id: str = "") -> bool:
        return (
            self.db.execute(
                "SELECT 1 FROM active_requests WHERE customer=? AND uncertain=1 AND request_id!=?",
                (customer, except_id),
            ).fetchone()
            is not None
        )

    def propose(self, steps: Steps) -> Turn:
        run, order = steps.run, steps.order
        if self._unsettled(run.session.customer_id):
            raise StopTurn("HUMAN_PENDING", "Cần đối soát giao dịch trước khi lập yêu cầu khác.")
        if steps.action == "ticket":
            call = TicketCall(
                call_id=call_id(),
                args={"order_id": order.order_id, "subject": steps.message[:120].rstrip(". ")},
            )
        else:
            refund = steps.action == "refund"
            query = "hoàn đúng số tiền thực trả" if refund else "Sản phẩm đổi phải cùng mã SKU"
            result = run.read(
                SearchCall(call_id=call_id(), args={"query": query, "sku": order.sku})
            )
            ref = "hoan-tien#1" if refund else "doi-tra#3"
            if not isinstance(result, SearchResult) or not any(
                p.chunk_id == ref and p.sku in (None, order.sku) for p in result.data
            ):
                raise StopTurn("HUMAN_PENDING", "Cần kiểm tra chính sách đổi trả.")
            call = ReturnCall(
                call_id=call_id(),
                args={
                    "order_id": order.order_id,
                    "action": steps.action,
                    "amount_vnd": order.paid_vnd if refund else None,
                    "sku": None if refund else order.sku,
                },
            )
        if run.tool_calls + 2 > MAX_TOOLS:
            raise StopTurn("LIMITED", "Không còn đủ lượt gọi để ghi và đối soát.")
        proposal = self.shop.propose(run.session, call, run.evidence)
        if not isinstance(proposal, Proposal):
            raise StopTurn("DENIED", "Yêu cầu chưa đủ điều kiện thực hiện.")
        if proposal.session != run.session or proposal.write != call:
            raise StopTurn("HUMAN_PENDING", "Thông tin phiếu không khớp yêu cầu.")
        key = proposal.request_id
        try:
            with self.db:
                self.db.execute(
                    "INSERT INTO active_requests(request_id,customer,thread) VALUES (?,?,?)",
                    (key, run.session.customer_id, run.session.thread_id),
                )
        except sqlite3.IntegrityError:
            if key not in self.pending():
                self.shop.cancel(key)
            raise StopTurn("HUMAN_PENDING", "Đã có phiếu khác đang chờ xử lý.") from None
        self.graph.invoke(
            {
                "proposal": proposal.model_dump(mode="json"),
                "tool_calls": run.tool_calls,
                "model_calls": run.model_calls,
            },
            self._config(key),
            durability="sync",
        )
        run.event("checkpoint_pause", request_id=key)
        return Turn(
            status="WAIT_APPROVAL",
            message=f"{describe(proposal)}. Đang chờ duyệt {key}.",
            request_id=key,
        )

    def resume(self, session: Session, approval: Approval) -> Turn:
        key = approval.request_id
        config = self._config(key)
        snapshot = self.graph.get_state(config)
        state = snapshot.values
        if "proposal" not in state:
            raise ValueError("Không tìm thấy phiếu.")
        proposal = Proposal.model_validate(state["proposal"])
        if (
            proposal.session != session
            or approval.thread_id != session.thread_id
            or approval.at < session.as_of
            or approval.actor_id == session.customer_id
            or (isinstance(proposal.write, ReturnCall) and approval.role != "manager")
        ):
            raise ValueError("Sai phiên hoặc quyền duyệt.")
        decision = approval.model_dump(mode="json")
        if "approval" in state and state["approval"] != decision:
            raise ValueError("Phiếu đã có quyết định khác.")
        if "turn" in state:
            return Turn.model_validate(state["turn"])
        if key not in self.pending():
            raise ValueError("Phiếu đã bị hủy.")
        if approval.decision == "approve" and self._unsettled(session.customer_id, key):
            raise ValueError("Khách đang có giao dịch cần đối soát.")
        if snapshot.next == ("execute",):
            config["configurable"]["recovering"] = True
            command = None
        elif snapshot.interrupts and snapshot.interrupts[0].value == state["proposal"]:
            command = Command(resume=decision)
        else:
            raise ValueError("Checkpoint không khớp yêu cầu.")
        self.shop.record_decision(session, approval)
        # Preserve a write barrier if the process exits during execution.
        if approval.decision == "approve":
            with self.db:
                self.db.execute("UPDATE active_requests SET uncertain=1 WHERE request_id=?", (key,))
        outcome = self.graph.invoke(command, config, durability="sync")
        turn = Turn.model_validate(outcome["turn"])
        if turn.status != "HUMAN_PENDING":
            self._close(key)
        return turn

    def _execute(self, state: State, config):
        proposal = Proposal.model_validate(state["proposal"])
        decision = Approval.model_validate(state["approval"])
        session = proposal.session.model_copy(update={"as_of": decision.at})
        run = self.make_run(session)
        run.model_calls = state["model_calls"]
        run.tool_calls = state["tool_calls"]
        key = proposal.request_id
        run.event(
            "approval",
            audit=True,
            request_id=key,
            actor=decision.actor_id,
            role=decision.role,
            decision=decision.decision,
        )
        if decision.decision != "approve":
            if decision.decision == "revise":
                self.shop.cancel(key)
            turn = Turn(status="DENIED", message="Yêu cầu chưa được duyệt.", request_id=key)
        else:
            try:
                receipt = _settle(
                    run, proposal, decision, config["configurable"].get("recovering", False)
                )
                turn = self._answer(run, proposal, receipt)
            except StopTurn as stop:
                status = "DENIED" if stop.turn.status == "DENIED" else "HUMAN_PENDING"
                turn = Turn(status=status, message=stop.turn.message, request_id=key)
        run.event(
            "turn_end",
            request_id=key,
            status=turn.status,
            tool_calls=run.tool_calls,
            model_calls=run.model_calls,
        )
        return {"turn": turn.model_dump(mode="json")}

    def _answer(self, run, proposal, receipt):
        if receipt:
            draft = Draft(
                message=f"{describe(proposal)}. Đã xác minh mã {receipt.record_id}.",
                claims=[],
                call_ids=[r.call_id for r in run.evidence],
            )
            verdict = self.verify(run.session, draft, run.evidence, self.events)
            if verdict.decision == "pass":
                return Turn(status="DONE", message=draft.message, request_id=proposal.request_id)
        return Turn(
            status="HUMAN_PENDING",
            message="Cần nhân viên đối soát trước khi ghi thêm.",
            request_id=proposal.request_id,
        )
