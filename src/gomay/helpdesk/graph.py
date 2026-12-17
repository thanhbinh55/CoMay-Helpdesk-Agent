"""LangGraph as the outer layer: who acts next, and where the thread waits.

    START -> converse -> END
                 `-> approval (interrupt) -> execute -> END

`converse` runs one harness turn. When a request needs a person, the graph stops at `interrupt()` and its
SQLite checkpoint keeps the place, so staff can decide hours later in another process. The shop and the
thread log stay the source of truth: a lost checkpoint costs nothing, and a repeated `execute` reads the
receipt back instead of writing again.
"""

import sqlite3
from pathlib import Path
from typing import TypedDict

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from gomay.contracts.agent import Session, Turn
from gomay.contracts.shop import Approval, Proposal
from gomay.harness.abort import AbortSignal

from .agent import HelpdeskAgent, thread_key


class State(TypedDict, total=False):
    """Plain JSON only, so a checkpoint never depends on our classes."""

    session: dict
    message: str
    turn: dict
    approval: dict


def open_checkpoints(path: Path) -> SqliteSaver:
    path.touch(mode=0o600)
    return SqliteSaver(sqlite3.connect(path, check_same_thread=False))


class HelpdeskGraph:
    """Same two methods as contract v1: `run_turn` for customers, `resume` for staff."""

    def __init__(self, agent: HelpdeskAgent, checkpoints: BaseCheckpointSaver) -> None:
        self.agent = agent
        self._signals: dict[str, AbortSignal] = {}
        graph = StateGraph(State)
        graph.add_node("converse", self._converse)
        graph.add_node("approval", self._approval)
        graph.add_node("execute", self._execute)
        graph.add_edge(START, "converse")
        graph.add_conditional_edges("converse", self._after_turn, ["approval", END])
        graph.add_edge("approval", "execute")
        graph.add_edge("execute", END)
        self.graph = graph.compile(checkpointer=checkpoints)

    # --- contract v1 ---

    def run_turn(
        self, session: Session, message: str, *, signal: AbortSignal | None = None
    ) -> Turn:
        """A new message restarts at `converse`, even while a request waits for approval."""
        key = thread_key(session)
        if signal:
            self._signals[key] = signal
        try:
            start = {"session": session.model_dump(mode="json"), "message": message}
            return self._turn(self.graph.invoke(start, self._config(session)))
        finally:
            self._signals.pop(key, None)

    def resume(self, session: Session, approval: Approval) -> Turn:
        config = self._config(session)
        snapshot = self.graph.get_state(config)
        decision = approval.model_dump(mode="json")
        waiting = [i.value["request_id"] for i in snapshot.interrupts]
        if approval.request_id in waiting:
            return self._turn(self.graph.invoke(Command(resume=decision), config))
        if snapshot.next == ("execute",):
            # A refused or interrupted attempt stopped here. Try again with this decision.
            self.graph.update_state(config, {"approval": decision}, as_node="approval")
            return self._turn(self.graph.invoke(None, config))
        return self.agent.resume(session, approval)  # No checkpoint. The log knows enough.

    def mermaid(self) -> str:
        return self.graph.get_graph().draw_mermaid()

    # --- nodes ---

    def _converse(self, state: State) -> State:
        session = Session.model_validate(state["session"])
        signal = self._signals.get(thread_key(session))
        turn = self.agent.run_turn(session, state["message"], signal=signal)
        return {"turn": turn.model_dump(mode="json")}

    def _after_turn(self, state: State) -> str:
        """Ask the shop, not the turn: an unrelated question must not drop a waiting request."""
        return "approval" if self._waiting(state) else END

    def _approval(self, state: State) -> State:
        """Everything before `interrupt` runs again on resume, so this node only reads."""
        waiting = self._waiting(state)
        request_id = waiting.request_id if waiting else state["turn"]["request_id"]
        return {"approval": interrupt({"request_id": request_id})}

    def _execute(self, state: State) -> State:
        """Continue the run that proposed the write. A later message has its own run id."""
        approval = Approval.model_validate(state["approval"])
        proposal = self.agent.shop.proposal(approval.request_id)
        session = proposal.session if proposal else Session.model_validate(state["session"])
        return {"turn": self.agent.resume(session, approval).model_dump(mode="json")}

    # --- helpers ---

    def _waiting(self, state: State) -> Proposal | None:
        mine = thread_key(Session.model_validate(state["session"]))
        return next((p for p in self.agent.pending() if thread_key(p.session) == mine), None)

    @staticmethod
    def _config(session: Session) -> dict:
        return {"configurable": {"thread_id": thread_key(session)}}

    @staticmethod
    def _turn(state: State) -> Turn:
        return Turn.model_validate(state["turn"])
