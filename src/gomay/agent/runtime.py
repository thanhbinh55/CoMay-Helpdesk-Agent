from collections.abc import Callable
from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from gomay.contracts.agent import Session, Triage, Turn
from gomay.contracts.knowledge import Fact
from gomay.contracts.quality import Claim, Draft, Event, Verdict
from gomay.contracts.shop import (
    Approval,
    OrderCall,
    OrderResult,
    SearchCall,
    SearchResult,
    StockCall,
    StockResult,
    ToolResult,
)

from .planner import plan


class State(TypedDict, total=False):
    session: Session
    message: str
    triage: Triage
    evidence: list[ToolResult]
    draft: Draft
    turn: Turn


class Runtime:
    def __init__(
        self,
        *,
        recall: Callable[[Session, str], list[Fact]],
        dispatch: Callable,
        verify: Callable[..., Verdict],
        events: list[Event],
    ):
        self.recall = recall
        self.dispatch = dispatch
        self.verify = verify
        self.events = events
        graph = StateGraph(State)
        graph.add_node("classify", self._classify)
        graph.add_node("read", self._read)
        graph.add_node("check", self._check)
        graph.add_edge(START, "classify")
        graph.add_edge("classify", "read")
        graph.add_edge("read", "check")
        graph.add_edge("check", END)
        self.graph = graph.compile()

    def _classify(self, state: State) -> dict:
        session, message = state["session"], state["message"]
        return {"triage": plan(session, message, self.recall(session, message), [])}

    def _read(self, state: State) -> dict:
        # TODO(A2): use the plan, fresh call IDs, loop budget and stop rules.
        session, task = state["session"], state["triage"]
        order = self.dispatch(session, OrderCall(call_id="t1", args={"order_id": task.order_id}))
        evidence = [order]
        claims = []
        if not isinstance(order, OrderResult) or order.data.sku != task.sku:
            message = "Chưa xác minh được đơn và sản phẩm."
        else:
            stock = self.dispatch(session, StockCall(call_id="t2", args={"sku": order.data.sku}))
            evidence.append(stock)
            if not isinstance(stock, StockResult):
                message = "Chưa xác định được tồn kho."
            elif stock.data.available > 0:
                message = f"{task.sku} còn hàng. Cần kiểm tra điều kiện đổi và xin duyệt."
            else:
                policy = self.dispatch(
                    session,
                    SearchCall(
                        call_id="t3", args={"query": "hoàn đúng số tiền thực trả", "sku": task.sku}
                    ),
                )
                evidence.append(policy)
                message = f"{task.sku} hết hàng. Chưa xác nhận quyền hoàn tiền."
                if isinstance(policy, SearchResult):
                    for p in policy.data:
                        if p.chunk_id == "hoan-tien#1":
                            claims.append(Claim(claim=p.content, refs=[p.chunk_id]))
                            message += f" {p.content} [{p.chunk_id}]"
        draft = Draft(message=message, claims=claims, call_ids=[r.call_id for r in evidence])
        return {"draft": draft, "evidence": evidence}

    def _check(self, state: State) -> dict:
        draft = state["draft"]
        verdict = self.verify(state["session"], draft, state["evidence"], self.events)
        if verdict.decision != "pass":
            return {"turn": Turn(status="HUMAN_PENDING", message="Cần nhân viên xác minh.")}
        return {"turn": Turn(status="LIMITED", message=draft.message)}

    def run_turn(self, session: Session, message: str) -> Turn:
        return self.graph.invoke({"session": session, "message": message})["turn"]

    def resume(self, session: Session, approval: Approval) -> Turn:
        raise NotImplementedError("A3 · Checkpoint và interrupt trước thao tác ghi.")
